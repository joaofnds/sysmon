// Command claude-sign-in signs sysmon-exporter in to Claude.ai in the browser, asking
// only to read the profile and its usage, and saves the login where the claude collector
// reads it.
package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"os"
	"os/exec"
	"os/signal"
	"syscall"

	"sysmon-exporter/claude"
)

func main() {
	path := flag.String("login", "secrets/claude-login", "file to save the login in")
	flag.Parse()

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	if err := claude.SignIn(ctx, *path, openBrowser); err != nil {
		log.Fatal(err)
	}
	fmt.Printf("Saved the Claude.ai login in %s\n", *path)
}

// openBrowser prints the sign-in's address before it opens the browser, so the user can
// still visit it when the browser does not open, while the sign-in waits for it.
func openBrowser(authorizeURL string) {
	_, _ = fmt.Fprintf(os.Stderr, "Sign in to Claude.ai in the browser. If it did not open, visit\n%s\n", authorizeURL)
	if err := exec.Command("/usr/bin/open", authorizeURL).Run(); err != nil {
		_, _ = fmt.Fprintf(os.Stderr, "Could not open the browser: %v\n", err)
	}
}
