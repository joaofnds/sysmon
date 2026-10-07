package prom

import (
	"strings"
	"testing"
)

func TestWrite(t *testing.T) {
	t.Run("writes a family's header and its samples", func(t *testing.T) {
		var b strings.Builder

		Family(&b, "sysmon_fan_rpm", Gauge, "Speed of each fan.")
		Sample(&b, "sysmon_fan_rpm", Labels{{"fan", "0"}}, 1200.5)
		Sample(&b, "sysmon_fan_rpm", nil, 1e10)
		Sample(&b, "sysmon_fan_rpm", nil, 1e20)

		want := "# HELP sysmon_fan_rpm Speed of each fan.\n" +
			"# TYPE sysmon_fan_rpm gauge\n" +
			`sysmon_fan_rpm{fan="0"} 1200.5` + "\n" +
			"sysmon_fan_rpm 10000000000\n" +
			"sysmon_fan_rpm 1e+20\n"
		if b.String() != want {
			t.Fatalf("got\n%s\nwant\n%s", b.String(), want)
		}
	})

	t.Run("escapes label values as the text format does", func(t *testing.T) {
		var b strings.Builder

		Sample(&b, "m", Labels{{"app", "a\\b\"c\nd\te\x00"}}, 1)

		if want := "m{app=\"a\\\\b\\\"c\\nd\te\x00\"} 1\n"; b.String() != want {
			t.Fatalf("got %q, want %q", b.String(), want)
		}
	})
}
