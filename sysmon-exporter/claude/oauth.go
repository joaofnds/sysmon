package claude

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"time"
)

const (
	// claudeCodeClientID is Claude Code's OAuth client. The usage API takes logins only from
	// Claude's own clients, so the exporter signs in as Claude Code does.
	claudeCodeClientID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"

	// profileScope is the one scope the usage API needs. It reads the account and its usage
	// but spends none of the plan.
	profileScope = "user:profile"
)

var (
	errTokenEndpoint    = errors.New("the OAuth token endpoint answered with an error status")
	errLoginExpired     = errors.New("the Claude.ai login expired, sign in again with bin/sysmon claude sign-in")
	errIncompleteTokens = errors.New("the OAuth token endpoint's answer lacks a token or its lifetime")
	errUnexpectedScope  = errors.New("the OAuth token endpoint granted a scope other than " + profileScope)
)

// oauthAPI is the sign-in page and the token endpoint Claude Code signs in and refreshes
// its login with. Anthropic documents neither.
type oauthAPI struct {
	client       *http.Client
	authorizeURL string
	tokenURL     string
	now          func() time.Time
}

func anthropicOAuth() oauthAPI {
	return oauthAPI{
		client:       &http.Client{Timeout: 15 * time.Second},
		authorizeURL: "https://claude.com/cai/oauth/authorize",
		tokenURL:     "https://platform.claude.com/v1/oauth/token",
		now:          time.Now,
	}
}

// signInCode is what a browser sign-in hands back, with the PKCE verifier and the
// redirect that prove this process asked for it.
type signInCode struct {
	code        string
	verifier    string
	redirectURI string
	state       string
}

func (o oauthAPI) exchange(ctx context.Context, c signInCode) (login, error) {
	return o.token(ctx, map[string]string{
		"grant_type":    "authorization_code",
		"code":          c.code,
		"code_verifier": c.verifier,
		"redirect_uri":  c.redirectURI,
		"state":         c.state,
		"client_id":     claudeCodeClientID,
	})
}

// refresh gets the next login. The refresh token it spends stops working, so the caller
// saves the login it returns.
func (o oauthAPI) refresh(ctx context.Context, refreshToken string) (login, error) {
	return o.token(ctx, map[string]string{
		"grant_type":    "refresh_token",
		"refresh_token": refreshToken,
		"scope":         profileScope,
		"client_id":     claudeCodeClientID,
	})
}

func (o oauthAPI) token(ctx context.Context, grant map[string]string) (login, error) {
	body, err := json.Marshal(grant)
	if err != nil {
		return login{}, fmt.Errorf("writing the token request: %w", err)
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, o.tokenURL, bytes.NewReader(body))
	if err != nil {
		return login{}, fmt.Errorf("building the token request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", "sysmon-claude-limits")

	issuedAt := o.now()
	resp, err := o.client.Do(req)
	if err != nil {
		return login{}, fmt.Errorf("calling the token endpoint: %w", err)
	}

	defer func() { _ = resp.Body.Close() }()

	answer, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return login{}, fmt.Errorf("reading the token endpoint's answer: %w", err)
	}

	if resp.StatusCode != http.StatusOK {
		return login{}, refusal(resp, answer)
	}

	return parseTokens(answer, issuedAt)
}

// refusal tells a refresh token the endpoint no longer takes, which only a new sign-in
// fixes, from a refusal that can pass, such as throttling.
func refusal(resp *http.Response, answer []byte) error {
	code := oauthErrorCode(answer)
	if code == "invalid_grant" {
		return errLoginExpired
	}

	refused := statusError{endpoint: errTokenEndpoint, code: resp.StatusCode, status: resp.Status}
	if code == "" {
		return refused
	}
	return fmt.Errorf("%w: %s", refused, code)
}

// oauthErrorCode is the error code of an OAuth error answer, and empty for any other answer.
func oauthErrorCode(answer []byte) string {
	var oauthError struct {
		Error string `json:"error"`
	}
	if json.Unmarshal(answer, &oauthError) != nil {
		return ""
	}

	return oauthError.Error
}

func parseTokens(answer []byte, issuedAt time.Time) (login, error) {
	var tokens struct {
		AccessToken  string `json:"access_token"`
		RefreshToken string `json:"refresh_token"`
		ExpiresIn    int    `json:"expires_in"`
		Scope        string `json:"scope"`
	}
	if err := json.Unmarshal(answer, &tokens); err != nil {
		return login{}, fmt.Errorf("reading the token endpoint's answer: %w", err)
	}
	if tokens.AccessToken == "" || tokens.RefreshToken == "" || tokens.ExpiresIn <= 0 {
		return login{}, errIncompleteTokens
	}
	if tokens.Scope != profileScope {
		return login{}, fmt.Errorf("%w: %q", errUnexpectedScope, tokens.Scope)
	}

	return login{
		AccessToken:  tokens.AccessToken,
		RefreshToken: tokens.RefreshToken,
		ExpiresAt:    issuedAt.Add(time.Duration(tokens.ExpiresIn) * time.Second),
	}, nil
}
