// Package claude reads how much of each usage limit of this Mac's Claude plan is used
// and when each limit resets. It reads them with the Claude.ai login Claude Code keeps in
// the Keychain, and never refreshes that login.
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
	credentials func(context.Context) ([]byte, error)
	api         usageAPI
	reads       readsPage
	now         func() time.Time
}

func New() *Collector {
	return &Collector{credentials: keychainCredentials, api: anthropicUsageAPI(), now: time.Now}
}

// Write reads the limits once and writes them in the Prometheus text format.
func (c *Collector) Write(ctx context.Context, w io.Writer) error {
	start := c.now()
	limits, err := readLimits(ctx, c.credentials, c.api)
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

func readLimits(ctx context.Context, credentials func(context.Context) ([]byte, error), api usageAPI) ([]limit, error) {
	item, err := credentials(ctx)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", errNoAccessToken, err)
	}

	token, err := accessToken(item)
	if err != nil {
		return nil, err
	}

	return api.limits(ctx, token)
}
