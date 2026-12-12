//go:build learning

package claude

import (
	"errors"
	"slices"
	"testing"
)

func TestUsageAPILearning(t *testing.T) {
	api := anthropicUsageAPI()

	// The session limit appears only while the plan reports a five-hour session, so only
	// the weekly limit is certain to be there.
	t.Run("reads the weekly limit of this Mac's plan", func(t *testing.T) {
		saved, err := loginFile{path: "../../secrets/claude-login"}.load()
		if err != nil {
			t.Fatal(err)
		}

		limits, err := api.limits(t.Context(), saved.AccessToken)

		if err != nil {
			t.Fatal(err)
		}
		if !slices.ContainsFunc(limits, func(l limit) bool { return l.Kind == "weekly_all" }) {
			t.Fatalf("got %+v, want a weekly_all limit", limits)
		}
	})

	t.Run("when the token is unknown", func(t *testing.T) {
		t.Run("reports the error status", func(t *testing.T) {
			_, err := api.limits(t.Context(), "unknown")

			if !errors.Is(err, errUsageAPI) {
				t.Fatalf("got %v, want %v", err, errUsageAPI)
			}
		})
	})
}

func TestOAuthAPILearning(t *testing.T) {
	t.Run("when the refresh token is unknown", func(t *testing.T) {
		t.Run("reports the login expired", func(t *testing.T) {
			_, err := anthropicOAuth().refresh(t.Context(), "unknown")

			if !errors.Is(err, errLoginExpired) {
				t.Fatalf("got %v, want %v", err, errLoginExpired)
			}
		})
	})
}
