package main

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestParseCollectors(t *testing.T) {
	t.Run("picks the collectors named", func(t *testing.T) {
		got, err := parseCollectors("machine,claude")

		if err != nil || !slices.Equal(got, []string{"machine", "claude"}) {
			t.Fatalf("got %v, %v, want [machine claude]", got, err)
		}
	})

	for _, list := range []string{"apps,gpu", "", "apps,apps"} {
		t.Run("refuses "+list, func(t *testing.T) {
			_, err := parseCollectors(list)

			if err == nil {
				t.Fatalf("got no error for %q", list)
			}
		})
	}
}

func TestParseAppsKeep(t *testing.T) {
	for list, want := range map[string][]string{
		"sysmon-exporter,otelcol-contrib":  {"sysmon-exporter", "otelcol-contrib"},
		"sysmon-exporter, otelcol-contrib": {"sysmon-exporter", "otelcol-contrib"},
		"":                                 nil,
	} {
		t.Run("reads "+list, func(t *testing.T) {
			got := parseAppsKeep(list)

			if !slices.Equal(got, want) {
				t.Fatalf("got %q, want %q", got, want)
			}
		})
	}
}

func get(handler http.Handler, path string) *httptest.ResponseRecorder {
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, httptest.NewRequest(http.MethodGet, path, nil))
	return response
}

func TestCollectors(t *testing.T) {
	t.Run("serves each collector at its own page, whether or not the others fail", func(t *testing.T) {
		ctx, cancel := context.WithCancel(t.Context())
		cancel()
		c := newCollectors(ctx)

		c.run("good", time.Minute, time.Second, func(_ context.Context, w io.Writer) error {
			_, err := io.WriteString(w, "good 1\n")
			return err
		})
		c.run("bad", time.Minute, time.Second, func(context.Context, io.Writer) error { return errNettopTimedOut })
		c.wait()

		good, bad := get(c.mux, "/metrics/good"), get(c.mux, "/metrics/bad")
		if good.Code != http.StatusOK || !strings.HasPrefix(good.Body.String(), "good 1\n") || bad.Code != http.StatusServiceUnavailable {
			t.Fatalf("got %d with %q and %d, want %d with good 1 and %d", good.Code, good.Body.String(), bad.Code, http.StatusOK, http.StatusServiceUnavailable)
		}
	})
}
