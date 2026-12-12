package main

import (
	"path"
	"regexp"
	"strings"
)

type group struct {
	App     string
	Process string
}

func groupOf(executable string) group {
	process := path.Base(executable)
	for part := range strings.SplitSeq(executable, "/") {
		if app, ok := strings.CutSuffix(part, ".app"); ok {
			return group{App: app, Process: process}
		}
	}

	if project, ok := cargoProject(executable); ok {
		return group{App: project + " tests", Process: cargoHash.ReplaceAllString(process, "")}
	}

	return group{App: process, Process: process}
}

var cargoHash = regexp.MustCompile(`-[0-9a-f]{16}$`)

// cargoProject names the project whose Cargo build put executable in its
// target/<profile>/deps directory, where each test binary carries a hash that changes on
// every build.
func cargoProject(executable string) (string, bool) {
	deps := path.Dir(executable)
	target := path.Dir(path.Dir(deps))
	if path.Base(deps) != "deps" || path.Base(target) != "target" {
		return "", false
	}
	return path.Base(path.Dir(target)), true
}
