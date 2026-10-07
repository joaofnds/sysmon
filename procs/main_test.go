package main

import (
	"slices"
	"testing"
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
