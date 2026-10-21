package claude

import (
	"bytes"
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const (
	oneSessionLimit = `{"limits": [{"kind": "session", "percent": 18, "resets_at": null, "scope": null}]}`
	sessionLine     = `claude_limit_used_percent{limit="session",model="",surface=""} 18`

	// refreshedTokens renews a login to "access", the one access token stubUsageAPI takes.
	refreshedTokens = `{"access_token": "access", "refresh_token": "next-refresh", "expires_in": 28800, "scope": "user:profile"}`
	refusedRefresh  = `{"error": "invalid_grant", "error_description": "refresh token expired"}`
)

var (
	freshLogin = login{AccessToken: "access", RefreshToken: "refresh", ExpiresAt: readAt.Add(8 * time.Hour)}
	// expiringLogin holds an access token stubUsageAPI refuses, so a read succeeds with it
	// only once the collector renews it.
	expiringLogin = login{AccessToken: "expiring", RefreshToken: "refresh", ExpiresAt: readAt.Add(time.Minute)}
	refreshed     = login{AccessToken: "access", RefreshToken: "next-refresh", ExpiresAt: readAt.Add(8 * time.Hour)}
)

func noLoginFile(t *testing.T) loginFile {
	return loginFile{path: filepath.Join(t.TempDir(), "claude-login")}
}

func fileHolding(t *testing.T, l login) loginFile {
	file := noLoginFile(t)
	if err := file.save(l); err != nil {
		t.Fatal(err)
	}
	return file
}

func renewing(t *testing.T) oauthAPI {
	_, oauth := newTokenEndpoint(t, http.StatusOK, refreshedTokens)
	return oauth
}

func refusingRenewal(t *testing.T) oauthAPI {
	_, oauth := newTokenEndpoint(t, http.StatusBadRequest, refusedRefresh)
	return oauth
}

func newTestCollector(file loginFile, oauth oauthAPI, api usageAPI) *Collector {
	return &Collector{file: file, oauth: oauth, api: api, now: func() time.Time { return readAt }}
}

func scrape(page http.Handler) *httptest.ResponseRecorder {
	response := httptest.NewRecorder()
	page.ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	return response
}

func assertSaved(t *testing.T, file loginFile, want login) {
	t.Helper()
	if saved, err := file.load(); err != nil || saved != want {
		t.Fatalf("got %+v, %v, want %+v saved", saved, err, want)
	}
}

func TestCollector(t *testing.T) {
	t.Run("writes the limits it read", func(t *testing.T) {
		c := newTestCollector(fileHolding(t, freshLogin), renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))
		var b bytes.Buffer

		err := c.Write(t.Context(), &b)

		if err != nil || !strings.Contains(b.String(), sessionLine) {
			t.Fatalf("got %v, want %s in\n%s", err, sessionLine, b.String())
		}
	})

	t.Run("reads with a login saved after it started", func(t *testing.T) {
		file := noLoginFile(t)
		c := newTestCollector(file, renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))
		_ = c.Write(t.Context(), &bytes.Buffer{})
		if err := file.save(freshLogin); err != nil {
			t.Fatal(err)
		}

		err := c.Write(t.Context(), &bytes.Buffer{})

		if err != nil {
			t.Fatal(err)
		}
	})

	t.Run("counts its reads on the reads page", func(t *testing.T) {
		c := newTestCollector(fileHolding(t, freshLogin), renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

		_ = c.Write(t.Context(), &bytes.Buffer{})

		assertServes(t, c.Reads(), `claude_limits_reads_total{outcome="ok"} 1`+"\n")
	})

	t.Run("records how long the read took and when it succeeded", func(t *testing.T) {
		c := newTestCollector(fileHolding(t, freshLogin), renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))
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

	t.Run("when the login is far from expiring", func(t *testing.T) {
		t.Run("reads without renewing it", func(t *testing.T) {
			file := fileHolding(t, freshLogin)
			c := newTestCollector(file, refusingRenewal(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

			err := c.Write(t.Context(), &bytes.Buffer{})

			if err != nil {
				t.Fatal(err)
			}
			assertSaved(t, file, freshLogin)
		})
	})

	t.Run("when the login expires soon", func(t *testing.T) {
		t.Run("reads with the renewed login", func(t *testing.T) {
			c := newTestCollector(fileHolding(t, expiringLogin), renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

			err := c.Write(t.Context(), &bytes.Buffer{})

			if err != nil {
				t.Fatal(err)
			}
		})

		t.Run("saves the renewed login before reading with it", func(t *testing.T) {
			file := fileHolding(t, expiringLogin)
			c := newTestCollector(file, renewing(t), stubUsageAPI(t, http.StatusTooManyRequests, `{"type":"error"}`))

			_ = c.Write(t.Context(), &bytes.Buffer{})

			assertSaved(t, file, refreshed)
		})
	})

	t.Run("when the renewed login cannot be saved", func(t *testing.T) {
		t.Run("keeps it and saves it on a later read", func(t *testing.T) {
			endpoint, oauth := newTokenEndpoint(t, http.StatusOK, refreshedTokens)
			file := fileHolding(t, expiringLogin)
			dir := filepath.Dir(file.path)
			c := newTestCollector(file, oauth, stubUsageAPI(t, http.StatusOK, oneSessionLimit))
			setMode(t, dir, 0o500)
			_ = c.Write(t.Context(), &bytes.Buffer{})
			setMode(t, dir, 0o700)

			err := c.Write(t.Context(), &bytes.Buffer{})

			if err != nil || len(endpoint.requests) != 1 {
				t.Fatalf("got %v after %d renewals, want a read after one", err, len(endpoint.requests))
			}
			assertSaved(t, file, refreshed)
		})
	})

	t.Run("when it stops during a renewal", func(t *testing.T) {
		t.Run("saves the renewed login", func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			cancel()
			file := fileHolding(t, expiringLogin)
			c := newTestCollector(file, renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

			_ = c.Write(ctx, &bytes.Buffer{})

			assertSaved(t, file, refreshed)
		})
	})

	t.Run("when no login is saved", func(t *testing.T) {
		t.Run("reports no login", func(t *testing.T) {
			c := newTestCollector(noLoginFile(t), renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

			err := c.Write(t.Context(), &bytes.Buffer{})

			if !errors.Is(err, errNoLogin) {
				t.Fatalf("got %v, want %v", err, errNoLogin)
			}
		})
	})

	t.Run("when the login can no longer be renewed", func(t *testing.T) {
		t.Run("reports the login expired", func(t *testing.T) {
			c := newTestCollector(fileHolding(t, expiringLogin), refusingRenewal(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

			err := c.Write(t.Context(), &bytes.Buffer{})

			if !errors.Is(err, errLoginExpired) {
				t.Fatalf("got %v, want %v", err, errLoginExpired)
			}
		})
	})

	t.Run("when it stops before the read ends", func(t *testing.T) {
		t.Run("leaves the read uncounted", func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			cancel()
			c := newTestCollector(fileHolding(t, freshLogin), renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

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
			c := newTestCollector(fileHolding(t, freshLogin), renewing(t), stubUsageAPI(t, http.StatusOK, oneSessionLimit))

			err := c.Write(ctx, &bytes.Buffer{})

			if !errors.Is(err, context.DeadlineExceeded) {
				t.Fatalf("got %v, want %v", err, context.DeadlineExceeded)
			}
			assertServes(t, c.Reads(), `claude_limits_reads_total{outcome="failed"} 1`+"\n")
		})
	})
}

// setMode changes dir's mode and restores a writable one when the test ends, so its
// temporary directory can be removed.
func setMode(t *testing.T, dir string, mode os.FileMode) {
	t.Helper()
	if err := os.Chmod(dir, mode); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(dir, 0o700) })
}
