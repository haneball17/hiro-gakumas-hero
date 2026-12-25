package extplugin

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io/fs"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestE2EMarketSetup 是插件市场端到端（tests/test_plugin_market_e2e.py）的桌面端一半：假市场上架 examples/advisor-plugin →
// 从市场装 → 同意 → 打开「考试出牌 · H.I.F」，把结果留在 HIRO_E2E_HOME 给 hiro 那一半接着跑。没设这个环境变量时跳过。
func TestE2EMarketSetup(t *testing.T) {
	home := os.Getenv("HIRO_E2E_HOME")
	if home == "" {
		t.Skip("端到端由 tests/test_plugin_market_e2e.py 驱动")
	}
	src := filepath.Join("..", "..", "examples", "advisor-plugin")
	var buf bytes.Buffer
	zw := zip.NewWriter(&buf)
	err := filepath.WalkDir(src, func(p string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() || strings.HasSuffix(p, ".yml") {
			return err
		}
		rel, _ := filepath.Rel(src, p)
		w, err := zw.Create(filepath.ToSlash(rel))
		if err != nil {
			return err
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		_, err = w.Write(b)
		return err
	})
	if err != nil || zw.Close() != nil {
		t.Fatal(err)
	}
	pkg := buf.Bytes()
	sum := sha256.Sum256(pkg)
	raw, _ := os.ReadFile(filepath.Join(src, "plugin.json"))
	var mm MarketManifest
	_ = json.Unmarshal(raw, &mm)
	entry := MarketEntry{ID: mm.ID, Name: mm.Name, Author: "初星助手", Category: "exam", Tier: "community", Version: mm.Version,
		SHA256: hex.EncodeToString(sum[:]), Size: int64(len(pkg)), Manifest: mm}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/plugins":
			_ = json.NewEncoder(w).Encode(map[string]any{"plugins": []MarketEntry{entry}, "blocked": []any{}})
		case "/api/plugins/" + mm.ID + "/versions/" + mm.Version + "/plugin.zip":
			_, _ = w.Write(pkg)
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	t.Setenv("HIRO_MARKET_API", srv.URL+"/api/plugins")
	m := &Manager{Home: home, Reg: (&pluginRegistry{}).r(), AppVersion: "0.2.0"}
	m.Load()
	defer m.Close()
	ctx := context.Background()
	if err := m.RefreshMarket(ctx); err != nil {
		t.Fatal(err)
	}
	if _, err := m.InstallFromMarket(ctx, mm.ID); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve(mm.ID); err != nil {
		t.Fatal(err)
	}
	if err := m.SetDecisionPoint(mm.ID, "exam_advisor", "hif", "", true); err != nil {
		t.Fatal(err)
	}
}
