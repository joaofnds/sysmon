package claude

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"
)

var errNoLogin = errors.New("no Claude.ai login saved, bin/sysmon claude sign-in saves one")

// renewBefore is how long before the access token expires the login is due for renewal,
// so a read never sends a token that expires on the way.
const renewBefore = 10 * time.Minute

// A login is the exporter's own Claude.ai sign-in: an access token the usage API takes
// until it expires, and the refresh token that gets the next one.
type login struct {
	AccessToken  string
	RefreshToken string
	ExpiresAt    time.Time
}

func (l login) dueForRenewal(now time.Time) bool {
	return now.Add(renewBefore).After(l.ExpiresAt)
}

// loginFile keeps the login on disk, readable by its owner only, since either token reads
// the plan's usage.
type loginFile struct {
	path string
}

type savedLogin struct {
	AccessToken  string    `json:"access_token"`
	RefreshToken string    `json:"refresh_token"`
	ExpiresAt    time.Time `json:"expires_at"`
}

func (f loginFile) load() (login, error) {
	body, err := os.ReadFile(f.path)
	if errors.Is(err, os.ErrNotExist) {
		return login{}, fmt.Errorf("%w: %s does not exist", errNoLogin, f.path)
	}
	if err != nil {
		return login{}, fmt.Errorf("reading the login: %w", err)
	}

	var saved savedLogin
	if err := json.Unmarshal(body, &saved); err != nil {
		return login{}, fmt.Errorf("reading the login in %s: %w", f.path, err)
	}
	if saved.AccessToken == "" || saved.RefreshToken == "" {
		return login{}, fmt.Errorf("%w: %s lacks a token", errNoLogin, f.path)
	}

	return login(saved), nil
}

// save replaces the login in one rename, so a reader finds the old login or the new one,
// never part of either, and syncs it first, so a crash cannot leave the rename without
// its contents.
func (f loginFile) save(l login) error {
	body, err := json.Marshal(savedLogin(l))
	if err != nil {
		return fmt.Errorf("writing the login: %w", err)
	}

	tmp, err := os.CreateTemp(filepath.Dir(f.path), "."+filepath.Base(f.path)+".*")
	if err != nil {
		return fmt.Errorf("saving the login: %w", err)
	}

	defer func() { _ = os.Remove(tmp.Name()) }()
	if _, err := tmp.Write(body); err != nil {
		_ = tmp.Close()
		return fmt.Errorf("saving the login: %w", err)
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		return fmt.Errorf("saving the login: %w", err)
	}
	if err := tmp.Close(); err != nil {
		return fmt.Errorf("saving the login: %w", err)
	}

	if err := os.Rename(tmp.Name(), f.path); err != nil {
		return fmt.Errorf("saving the login: %w", err)
	}

	return nil
}
