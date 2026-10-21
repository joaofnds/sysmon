// Package claude reads how much of each usage limit of this Mac's Claude plan is used
// and when each limit resets. It reads them with a Claude.ai login of its own, which
// bin/sysmon claude sign-in saves and the collector renews before it expires.
package claude

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"time"
)

// Collector reads the limits and keeps count of how its reads went.
type Collector struct {
	file  loginFile
	oauth oauthAPI
	api   usageAPI
	// unsaved is a renewed login the collector could not save yet. The saved login holds a
	// spent refresh token by then, so this one is the only login left.
	unsaved *login
	reads   readsPage
	now     func() time.Time
}

// New reads with the login saved at loginPath.
func New(loginPath string) *Collector {
	return &Collector{file: loginFile{path: loginPath}, oauth: anthropicOAuth(), api: anthropicUsageAPI(), now: time.Now}
}

// Write reads the limits once and writes them in the Prometheus text format.
func (c *Collector) Write(ctx context.Context, w io.Writer) error {
	start := c.now()
	limits, err := c.readLimits(ctx, start)
	if errors.Is(ctx.Err(), context.Canceled) {
		return ctx.Err()
	}

	end := c.now()
	c.reads.record(err, end.Sub(start), end)
	if err != nil {
		return err
	}

	writeMetrics(w, limits)
	return nil
}

// Reads serves how the reads went. It answers even while they fail.
func (c *Collector) Reads() http.Handler {
	return &c.reads
}

func (c *Collector) readLimits(ctx context.Context, now time.Time) ([]limit, error) {
	l, err := c.currentLogin()
	if err != nil {
		return nil, err
	}

	if l.dueForRenewal(now) {
		l, err = c.renew(ctx, l)
		if err != nil {
			return nil, err
		}
	}

	return c.api.limits(ctx, l.AccessToken)
}

func (c *Collector) currentLogin() (login, error) {
	if c.unsaved == nil {
		return c.file.load()
	}

	if err := c.file.save(*c.unsaved); err != nil {
		return login{}, err
	}

	l := *c.unsaved
	c.unsaved = nil
	return l, nil
}

// renew runs to the end even when ctx ends, within the token endpoint's own timeout,
// since the endpoint spends the old refresh token whether or not the answer arrives.
func (c *Collector) renew(ctx context.Context, l login) (login, error) {
	next, err := c.oauth.refresh(context.WithoutCancel(ctx), l.RefreshToken)
	if err != nil {
		return login{}, fmt.Errorf("renewing the login: %w", err)
	}

	if err := c.file.save(next); err != nil {
		c.unsaved = &next
		return login{}, err
	}

	return next, nil
}
