package claude

import (
	"bytes"
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

const (
	oneSessionLimit = `{"limits": [{"kind": "session", "percent": 18, "resets_at": null, "scope": null}]}`
	sessionLine     = `claude_limit_used_percent{limit="session",model="",surface=""} 18`
)

var errKeychainLocked = errors.New("the Keychain is locked")

func credentialsOf(token string) []byte {
	return []byte(`{"claudeAiOauth": {"accessToken": "` + token + `"}}`)
}

func keychainHolding(token string) func(context.Context) ([]byte, error) {
	return func(context.Context) ([]byte, error) { return credentialsOf(token), nil }
}

func lockedKeychain(context.Context) ([]byte, error) {
	return nil, errKeychainLocked
}

func newTestCollector(credentials func(context.Context) ([]byte, error), api usageAPI) *Collector {
	return &Collector{credentials: credentials, api: api, now: func() time.Time { return readAt }}
}

func scrape(page http.Handler) *httptest.ResponseRecorder {
	response := httptest.NewRecorder()
	page.ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	return response
}

func TestCollector(t *testing.T) {
	t.Run("writes the limits it read", func(t *testing.T) {
		c := newTestCollector(keychainHolding("access"), stubUsageAPI(t, http.StatusOK, oneSessionLimit))
		var b bytes.Buffer

		err := c.Write(t.Context(), &b)

		if err != nil || !strings.Contains(b.String(), sessionLine) {
			t.Fatalf("got %v, want %s in\n%s", err, sessionLine, b.String())
		}
	})

	t.Run("reads the token again on every read", func(t *testing.T) {
		item := credentialsOf("expired")
		c := newTestCollector(func(context.Context) ([]byte, error) { return item, nil }, stubUsageAPI(t, http.StatusOK, oneSessionLimit))
		_ = c.Write(t.Context(), &bytes.Buffer{})
		item = credentialsOf("access")

		err := c.Write(t.Context(), &bytes.Buffer{})

		if err != nil {
			t.Fatal(err)
		}
	})

	t.Run("counts its reads on the reads page", func(t *testing.T) {
		c := newTestCollector(lockedKeychain, stubUsageAPI(t, http.StatusOK, oneSessionLimit))

		err := c.Write(t.Context(), &bytes.Buffer{})

		if !errors.Is(err, errKeychainLocked) {
			t.Fatalf("got %v, want %v", err, errKeychainLocked)
		}
		assertServes(t, c.Reads(), `claude_limits_reads_total{outcome="no_login"} 1`+"\n")
	})

	t.Run("records how long the read took and when it succeeded", func(t *testing.T) {
		c := newTestCollector(keychainHolding("access"), stubUsageAPI(t, http.StatusOK, oneSessionLimit))
		now := readAt
		c.now = func() time.Time { now = now.Add(time.Second); return now }

		_ = c.Write(t.Context(), &bytes.Buffer{})

		body := scrape(c.Reads()).Body.String()
		for _, line := range []string{"claude_limits_last_read_duration_seconds 1\n", "claude_limits_last_success_timestamp_seconds 1790470802\n"} {
			if !strings.Contains(body, line) {
				t.Errorf("missing %q in\n%s", line, body)
			}
		}
	})

	t.Run("when it stops before the read ends", func(t *testing.T) {
		t.Run("leaves the read uncounted", func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			cancel()
			c := newTestCollector(keychainHolding("access"), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

			_ = c.Write(ctx, &bytes.Buffer{})

			if body := scrape(c.Reads()).Body.String(); strings.Contains(body, "claude_limits_reads_total{") {
				t.Fatalf("counted a read in\n%s", body)
			}
		})
	})

	t.Run("when the read runs out of time", func(t *testing.T) {
		t.Run("counts the read as failed", func(t *testing.T) {
			ctx, cancel := context.WithDeadline(t.Context(), readAt)
			defer cancel()
			c := newTestCollector(keychainHolding("access"), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

			err := c.Write(ctx, &bytes.Buffer{})

			if !errors.Is(err, context.DeadlineExceeded) {
				t.Fatalf("got %v, want %v", err, context.DeadlineExceeded)
			}
			assertServes(t, c.Reads(), `claude_limits_reads_total{outcome="failed"} 1`+"\n")
		})
	})
}
