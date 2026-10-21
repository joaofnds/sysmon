package claude

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"time"
)

var (
	errSignInRefused = errors.New("the Claude.ai sign-in handed back no code")
	errNoTCPAddress  = errors.New("the callback listener has no TCP address")
)

// SignIn has open show the user Claude.ai's sign-in, which asks only to read the profile
// and its usage, and saves the login it hands back at loginPath. It waits until the
// sign-in calls back or ctx ends.
func SignIn(ctx context.Context, loginPath string, open func(authorizeURL string)) error {
	return signIn(ctx, anthropicOAuth(), loginFile{path: loginPath}, open)
}

func signIn(ctx context.Context, oauth oauthAPI, file loginFile, open func(authorizeURL string)) error {
	verifier, state := randomToken(), randomToken()

	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return fmt.Errorf("listening for the sign-in's callback: %w", err)
	}

	address, ok := listener.Addr().(*net.TCPAddr)
	if !ok {
		_ = listener.Close()
		return errNoTCPAddress
	}

	redirectURI := fmt.Sprintf("http://localhost:%d/callback", address.Port)
	callbacks := make(chan url.Values, 1)
	server := &http.Server{Handler: callbackHandler(state, callbacks), ReadHeaderTimeout: 10 * time.Second}
	served := make(chan struct{})
	go func() {
		defer close(served)
		_ = server.Serve(listener)
	}()
	defer func() {
		_ = server.Close()
		<-served
	}()

	open(authorizeURL(oauth.authorizeURL, redirectURI, challengeOf(verifier), state))

	var answer url.Values
	select {
	case answer = <-callbacks:
	case <-ctx.Done():
		return ctx.Err()
	}

	code, err := codeFrom(answer)
	if err != nil {
		return err
	}

	l, err := oauth.exchange(ctx, signInCode{code: code, verifier: verifier, redirectURI: redirectURI, state: state})
	if err != nil {
		return fmt.Errorf("trading the sign-in's code for a login: %w", err)
	}

	return file.save(l)
}

// callbackHandler hands callbacks the first callback that carries the sign-in's state.
// It turns away any other, which came from a sign-in this process did not start, so a
// stray request cannot end this one.
func callbackHandler(state string, callbacks chan<- url.Values) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /callback", func(w http.ResponseWriter, r *http.Request) {
		answer := r.URL.Query()
		if answer.Get("state") != state {
			http.Error(w, "This callback belongs to another sign-in.", http.StatusBadRequest)
			return
		}

		select {
		case callbacks <- answer:
		default:
		}
		_, _ = io.WriteString(w, "Return to the terminal, which finishes the sign-in. You can close this tab.\n")
	})
	return mux
}

func authorizeURL(base, redirectURI, challenge, state string) string {
	query := url.Values{
		"code":                  {"true"},
		"client_id":             {claudeCodeClientID},
		"response_type":         {"code"},
		"redirect_uri":          {redirectURI},
		"scope":                 {profileScope},
		"code_challenge":        {challenge},
		"code_challenge_method": {"S256"},
		"state":                 {state},
	}
	return base + "?" + query.Encode()
}

func codeFrom(answer url.Values) (string, error) {
	if declined := answer.Get("error"); declined != "" {
		return "", fmt.Errorf("%w: %s", errSignInRefused, declined)
	}

	code := answer.Get("code")
	if code == "" {
		return "", errSignInRefused
	}

	return code, nil
}

func randomToken() string {
	b := make([]byte, 32)
	_, _ = rand.Read(b)
	return base64.RawURLEncoding.EncodeToString(b)
}

func challengeOf(verifier string) string {
	digest := sha256.Sum256([]byte(verifier))
	return base64.RawURLEncoding.EncodeToString(digest[:])
}
