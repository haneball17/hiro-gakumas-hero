package main

import (
	"context"
	"os"
	"path/filepath"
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

func TestOfflineRejectsInactiveVersion(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "active.json"), []byte(`{"current":"new"}`), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := holdActiveVersion(filepath.Join(root, "versions", "old")); err == nil {
		t.Fatal("inactive desktop")
	}
	f, err := holdActiveVersion(filepath.Join(root, "versions", "new"))
	if err != nil {
		t.Fatal(err)
	}
	f.Close()
}
