package claude

import (
	"encoding/json"
	"errors"
	"io"
	"maps"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

const issuedTokens = `{"access_token": "next-access", "refresh_token": "next-refresh", "expires_in": 28800, "scope": "user:profile"}`

var issuedLogin = login{AccessToken: "next-access", RefreshToken: "next-refresh", ExpiresAt: readAt.Add(8 * time.Hour)}

// tokenEndpoint answers like Anthropic's OAuth token endpoint: the given status and body
// for every request, which it keeps for the test to read.
type tokenEndpoint struct {
	status   int
	body     string
	requests []map[string]string
}

func newTokenEndpoint(t *testing.T, status int, body string) (*tokenEndpoint, oauthAPI) {
	endpoint := &tokenEndpoint{status: status, body: body}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var request map[string]string
		if r.URL.Path != "/v1/oauth/token" || r.Header.Get("Content-Type") != "application/json" ||
			json.NewDecoder(r.Body).Decode(&request) != nil {
			http.Error(w, `{"error": "invalid_request"}`, http.StatusBadRequest)
			return
		}
		endpoint.requests = append(endpoint.requests, request)
		w.WriteHeader(endpoint.status)
		_, _ = io.WriteString(w, endpoint.body)
	}))
	t.Cleanup(server.Close)
	return endpoint, oauthAPI{client: server.Client(), authorizeURL: server.URL + "/oauth/authorize", tokenURL: server.URL + "/v1/oauth/token",
		now: func() time.Time { return readAt }}
}

func TestOAuthAPI(t *testing.T) {
	t.Run("exchange", func(t *testing.T) {
		t.Run("trades the sign-in's code for a login", func(t *testing.T) {
			_, api := newTokenEndpoint(t, http.StatusOK, issuedTokens)

			got, err := api.exchange(t.Context(), signInCode{code: "code", verifier: "verifier", redirectURI: "http://localhost:1/callback", state: "state"})

			if err != nil || got != issuedLogin {
				t.Fatalf("got %+v, %v, want %+v", got, err, issuedLogin)
			}
		})

		t.Run("sends the code with the verifier that proves who asked for it", func(t *testing.T) {
			endpoint, api := newTokenEndpoint(t, http.StatusOK, issuedTokens)

			_, _ = api.exchange(t.Context(), signInCode{code: "code", verifier: "verifier", redirectURI: "http://localhost:1/callback", state: "state"})

			want := map[string]string{"grant_type": "authorization_code", "code": "code", "code_verifier": "verifier",
				"redirect_uri": "http://localhost:1/callback", "state": "state", "client_id": claudeCodeClientID}
			assertRequested(t, endpoint, want)
		})
	})

	t.Run("refresh", func(t *testing.T) {
		t.Run("trades the refresh token for the next login", func(t *testing.T) {
			_, api := newTokenEndpoint(t, http.StatusOK, issuedTokens)

			got, err := api.refresh(t.Context(), "refresh")

			if err != nil || got != issuedLogin {
				t.Fatalf("got %+v, %v, want %+v", got, err, issuedLogin)
			}
		})

		t.Run("asks for the profile scope only", func(t *testing.T) {
			endpoint, api := newTokenEndpoint(t, http.StatusOK, issuedTokens)

			_, _ = api.refresh(t.Context(), "refresh")

			want := map[string]string{"grant_type": "refresh_token", "refresh_token": "refresh", "scope": "user:profile", "client_id": claudeCodeClientID}
			assertRequested(t, endpoint, want)
		})

		t.Run("when the refresh token is no longer valid", func(t *testing.T) {
			t.Run("reports the login expired", func(t *testing.T) {
				_, api := newTokenEndpoint(t, http.StatusBadRequest, `{"error": "invalid_grant", "error_description": "refresh token expired"}`)

				_, err := api.refresh(t.Context(), "refresh")

				if !errors.Is(err, errLoginExpired) {
					t.Fatalf("got %v, want %v", err, errLoginExpired)
				}
			})
		})

		t.Run("when the endpoint refuses for another reason", func(t *testing.T) {
			t.Run("reports the error status", func(t *testing.T) {
				_, api := newTokenEndpoint(t, http.StatusTooManyRequests, `{"error": {"type": "rate_limit_error"}}`)

				_, err := api.refresh(t.Context(), "refresh")

				if refused, ok := errors.AsType[statusError](err); !ok || refused.code != http.StatusTooManyRequests {
					t.Fatalf("got %v, want a 429 status error", err)
				}
			})
		})

		t.Run("when the endpoint grants more than the profile scope", func(t *testing.T) {
			t.Run("refuses the login", func(t *testing.T) {
				_, api := newTokenEndpoint(t, http.StatusOK, `{"access_token": "next-access", "refresh_token": "next-refresh", "expires_in": 28800, "scope": "user:profile user:inference"}`)

				_, err := api.refresh(t.Context(), "refresh")

				if !errors.Is(err, errUnexpectedScope) {
					t.Fatalf("got %v, want %v", err, errUnexpectedScope)
				}
			})
		})

		t.Run("when the answer lacks a token", func(t *testing.T) {
			t.Run("reports a broken answer", func(t *testing.T) {
				_, api := newTokenEndpoint(t, http.StatusOK, `{"access_token": "next-access", "expires_in": 28800}`)

				_, err := api.refresh(t.Context(), "refresh")

				if !errors.Is(err, errIncompleteTokens) {
					t.Fatalf("got %v, want %v", err, errIncompleteTokens)
				}
			})
		})
	})
}

func assertRequested(t *testing.T, endpoint *tokenEndpoint, want map[string]string) {
	t.Helper()
	if len(endpoint.requests) != 1 || !maps.Equal(endpoint.requests[0], want) {
		t.Fatalf("got %v, want one request of %v", endpoint.requests, want)
	}
}
