package main

import (
	"os"
	"strings"
	"testing"
)

func TestMergePathKeepsOrderAndDropsDuplicates(t *testing.T) {
	sep := string(os.PathListSeparator)
	parts := []string{"/usr/bin", "/bin", "/opt/homebrew/bin", "/Users/x/.local/bin"}
	got := mergePath(strings.Join(parts[:2], sep), strings.Join(parts[2:], sep)+sep)
	if got != strings.Join(parts, sep) {
		t.Fatalf("got %q", got)
	}
}
