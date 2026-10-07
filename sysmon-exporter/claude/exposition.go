package claude

import (
	"io"

	"sysmon-exporter/prom"
)

func writeMetrics(w io.Writer, limits []limit) {
	prom.Family(w, "claude_limit_used_percent", prom.Gauge, "Share of the limit used so far, in percent.")
	for _, l := range limits {
		prom.Sample(w, "claude_limit_used_percent", labels(l), l.UsedPercent)
	}

	prom.Family(w, "claude_limit_reset_timestamp_seconds", prom.Gauge, "When the limit resets, in seconds since the Unix epoch.")
	for _, l := range limits {
		if l.ResetsAt.IsZero() {
			continue
		}
		prom.Sample(w, "claude_limit_reset_timestamp_seconds", labels(l), float64(l.ResetsAt.Unix()))
	}
}

func labels(l limit) prom.Labels {
	return prom.Labels{{"limit", l.Kind}, {"model", l.Model}, {"surface", l.Surface}}
}
