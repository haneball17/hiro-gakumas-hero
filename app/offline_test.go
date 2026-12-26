package main

import (
	"context"
	"testing"
)

func TestOfflineRefusesAllUpstreamUpdates(t *testing.T) {
	old := offlineRevision
	offlineRevision = "candidate"
	defer func() { offlineRevision = old }()
	u := &mygoUpdater{}
	ctx := context.Background()
	if u.Enabled() {
		t.Fatal("updater enabled")
	}
	if _, err := u.Check(ctx, false); err != errNoUpdate {
		t.Fatal(err)
	}
	if err := u.Install(ctx, nil); err != errNoUpdate {
		t.Fatal(err)
	}
	if err := (&Bootstrap{}).Upgrade(ctx, nil); err != errNoUpdate {
		t.Fatal(err)
	}
	if steps, e := PlanBootstrap(BootEnv{}); e == nil || len(steps) != 0 {
		t.Fatal(steps, e)
	}
}
