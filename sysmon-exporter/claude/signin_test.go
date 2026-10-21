package claude

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"maps"
	"net/http"
	"net/url"
	"testing"
)

// browser plays the user at the browser: it follows the authorize URL straight back to
// the redirect with each callback answer gives, and keeps the URL for the test to read.
type browser struct {
	t            *testing.T
	authorizeURL *url.URL
	answer       func(asked url.Values) []url.Values
}

func approving(asked url.Values) []url.Values {
	return []url.Values{{"code": {"code"}, "state": {asked.Get("state")}}}
}

func (b *browser) open(rawURL string) {
	authorize, err := url.Parse(rawURL)
	if err != nil {
		b.t.Error(err)
		return
	}

	b.authorizeURL = authorize
	for _, callback := range b.answer(authorize.Query()) {
		resp, err := http.Get(authorize.Query().Get("redirect_uri") + "?" + callback.Encode())
		if err != nil {
			b.t.Error(err)
			return
		}
		_ = resp.Body.Close()
	}
}

func signInApproved(t *testing.T) (*tokenEndpoint, url.Values) {
	t.Helper()
	endpoint, oauth := newTokenEndpoint(t, http.StatusOK, issuedTokens)
	b := &browser{t: t, answer: approving}

	if err := signIn(t.Context(), oauth, noLoginFile(t), b.open); err != nil {
		t.Fatal(err)
	}
	return endpoint, b.authorizeURL.Query()
}

func TestSignIn(t *testing.T) {
	t.Run("saves the login the sign-in hands back", func(t *testing.T) {
		_, oauth := newTokenEndpoint(t, http.StatusOK, issuedTokens)
		file := noLoginFile(t)

		err := signIn(t.Context(), oauth, file, (&browser{t: t, answer: approving}).open)

		if err != nil {
			t.Fatal(err)
		}
		assertSaved(t, file, issuedLogin)
	})

	t.Run("asks for the profile scope only", func(t *testing.T) {
		_, asked := signInApproved(t)

		want := map[string]string{"scope": "user:profile", "client_id": claudeCodeClientID, "response_type": "code", "code_challenge_method": "S256"}
		got := map[string]string{}
		for name := range want {
			got[name] = asked.Get(name)
		}
		if !maps.Equal(got, want) {
			t.Fatalf("got %v, want %v", got, want)
		}
	})

	t.Run("proves the code with the verifier its challenge came from", func(t *testing.T) {
		endpoint, asked := signInApproved(t)

		digest := sha256.Sum256([]byte(endpoint.requests[0]["code_verifier"]))

		if challenge := base64.RawURLEncoding.EncodeToString(digest[:]); challenge != asked.Get("code_challenge") {
			t.Fatalf("got verifier %q for challenge %q", endpoint.requests[0]["code_verifier"], asked.Get("code_challenge"))
		}
	})

	t.Run("trades the code with the redirect and state it was asked for", func(t *testing.T) {
		endpoint, asked := signInApproved(t)

		sent := endpoint.requests[0]

		if sent["code"] != "code" || sent["redirect_uri"] != asked.Get("redirect_uri") || sent["state"] != asked.Get("state") {
			t.Fatalf("got %v, want the code with the redirect and state of %v", sent, asked)
		}
	})

	t.Run("when a callback carries another state", func(t *testing.T) {
		t.Run("ignores it and signs in with the sign-in's own callback", func(t *testing.T) {
			endpoint, oauth := newTokenEndpoint(t, http.StatusOK, issuedTokens)
			forgedFirst := func(asked url.Values) []url.Values {
				return append([]url.Values{{"code": {"forged"}, "state": {"forged"}}}, approving(asked)...)
			}

			err := signIn(t.Context(), oauth, noLoginFile(t), (&browser{t: t, answer: forgedFirst}).open)

			if err != nil || len(endpoint.requests) != 1 || endpoint.requests[0]["code"] != "code" {
				t.Fatalf("got %v after token requests %v, want one for the code %q", err, endpoint.requests, "code")
			}
		})
	})

	t.Run("when the user declines the sign-in", func(t *testing.T) {
		t.Run("reports the sign-in refused", func(t *testing.T) {
			_, oauth := newTokenEndpoint(t, http.StatusOK, issuedTokens)
			declining := func(asked url.Values) []url.Values {
				return []url.Values{{"error": {"access_denied"}, "state": {asked.Get("state")}}}
			}

			err := signIn(t.Context(), oauth, noLoginFile(t), (&browser{t: t, answer: declining}).open)

			if !errors.Is(err, errSignInRefused) {
				t.Fatalf("got %v, want %v", err, errSignInRefused)
			}
		})
	})

	t.Run("when it stops before the sign-in calls back", func(t *testing.T) {
		t.Run("gives up", func(t *testing.T) {
			_, oauth := newTokenEndpoint(t, http.StatusOK, issuedTokens)
			ctx, cancel := context.WithCancel(t.Context())
			cancel()
			ignoring := func(url.Values) []url.Values { return nil }

			err := signIn(ctx, oauth, noLoginFile(t), (&browser{t: t, answer: ignoring}).open)

			if !errors.Is(err, context.Canceled) {
				t.Fatalf("got %v, want %v", err, context.Canceled)
			}
		})
	})
}
