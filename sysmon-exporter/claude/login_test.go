package claude

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestLoginFile(t *testing.T) {
	saved := login{AccessToken: "access", RefreshToken: "refresh", ExpiresAt: readAt.Add(8 * time.Hour)}

	t.Run("loads the login it saved", func(t *testing.T) {
		file := loginFile{path: filepath.Join(t.TempDir(), "claude-login")}

		if err := file.save(saved); err != nil {
			t.Fatal(err)
		}
		loaded, err := file.load()

		if err != nil || loaded != saved {
			t.Fatalf("got %+v, %v, want %+v", loaded, err, saved)
		}
	})

	t.Run("saves the login readable by its owner only", func(t *testing.T) {
		file := loginFile{path: filepath.Join(t.TempDir(), "claude-login")}

		if err := file.save(saved); err != nil {
			t.Fatal(err)
		}

		info, err := os.Stat(file.path)
		if err != nil || info.Mode().Perm() != 0o600 {
			t.Fatalf("got %v, %v, want mode 0600", info.Mode().Perm(), err)
		}
	})

	t.Run("when no login is saved", func(t *testing.T) {
		t.Run("reports no login", func(t *testing.T) {
			_, err := loginFile{path: filepath.Join(t.TempDir(), "claude-login")}.load()

			if !errors.Is(err, errNoLogin) {
				t.Fatalf("got %v, want %v", err, errNoLogin)
			}
		})
	})

	t.Run("when the saved login lacks a token", func(t *testing.T) {
		t.Run("reports no login", func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "claude-login")
			if err := os.WriteFile(path, []byte(`{"access_token": "access"}`), 0o600); err != nil {
				t.Fatal(err)
			}

			_, err := loginFile{path: path}.load()

			if !errors.Is(err, errNoLogin) {
				t.Fatalf("got %v, want %v", err, errNoLogin)
			}
		})
	})
}
