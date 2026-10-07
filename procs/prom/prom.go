// Package prom writes metrics in the Prometheus text format.
package prom

import (
	"io"
	"math"
	"strconv"
	"strings"
)

// Kind is a metric family's type.
type Kind string

const (
	Counter Kind = "counter"
	Gauge   Kind = "gauge"
)

// Labels holds a sample's label names and values, in the order they are written.
type Labels [][2]string

// Family writes the HELP and TYPE lines that start a family's samples.
func Family(w io.Writer, name string, kind Kind, help string) {
	_, _ = io.WriteString(w, "# HELP "+name+" "+help+"\n# TYPE "+name+" "+string(kind)+"\n")
}

// Sample writes one sample of a family.
func Sample(w io.Writer, name string, labels Labels, v float64) {
	var b strings.Builder
	b.WriteString(name)
	if len(labels) > 0 {
		b.WriteByte('{')
		for i, l := range labels {
			if i > 0 {
				b.WriteByte(',')
			}
			b.WriteString(l[0] + `="` + escaper.Replace(l[1]) + `"`)
		}
		b.WriteByte('}')
	}
	b.WriteString(" " + number(v) + "\n")
	_, _ = io.WriteString(w, b.String())
}

// Single writes a family that has one sample with no labels.
func Single(w io.Writer, name string, kind Kind, help string, v float64) {
	Family(w, name, kind, help)
	Sample(w, name, nil, v)
}

// number writes whole numbers in full, so counts, bytes and timestamps read as they are.
func number(v float64) string {
	if v == math.Trunc(v) && math.Abs(v) < 1e15 {
		return strconv.FormatFloat(v, 'f', -1, 64)
	}
	return strconv.FormatFloat(v, 'g', -1, 64)
}

var escaper = strings.NewReplacer(`\`, `\\`, `"`, `\"`, "\n", `\n`)
