package extplugin

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

// fakeMarketPkgs：假的插件市场，目录 + 包下载（/api/plugins/<id>/versions/<ver>/plugin.zip）
type fakeMarketPkgs struct {
	mu      sync.Mutex
	entries []MarketEntry
	zips    map[string][]byte // "<id>@<ver>" → zip
	badSHA  bool              // 目录里的 sha256 给错的
}

func (f *fakeMarketPkgs) put(t *testing.T, man map[string]any) {
	t.Helper()
	b, _ := json.Marshal(man)
	z := zipOf(t, map[string]string{"plugin.json": string(b)}, nil)
	sum := sha256.Sum256(z)
	id, ver := man["id"].(string), man["version"].(string)
	var mm MarketManifest
	_ = json.Unmarshal(b, &mm)
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.zips == nil {
		f.zips = map[string][]byte{}
	}
	f.zips[id+"@"+ver] = z
	e := MarketEntry{ID: id, Name: mm.Name, Author: "alice", Category: "tools", Tier: "community", Version: ver,
		SHA256: hex.EncodeToString(sum[:]), Size: int64(len(z)), Manifest: mm}
	for i := range f.entries {
		if f.entries[i].ID == id {
			f.entries[i] = e
			return
		}
	}
	f.entries = append(f.entries, e)
}

// edit 改目录里某一项（评分、tier 之类）
func (f *fakeMarketPkgs) edit(id string, fn func(e *MarketEntry)) {
	f.mu.Lock()
	defer f.mu.Unlock()
	for i := range f.entries {
		if f.entries[i].ID == id {
			fn(&f.entries[i])
		}
	}
}

func (f *fakeMarketPkgs) serve(t *testing.T) {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		defer f.mu.Unlock()
		p := strings.TrimPrefix(r.URL.Path, "/api/plugins")
		if p == "" || p == "/" {
			es := append([]MarketEntry(nil), f.entries...)
			if f.badSHA {
				for i := range es {
					es[i].SHA256 = strings.Repeat("0", 64)
				}
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"plugins": es, "blocked": []any{}})
			return
		}
		parts := strings.Split(strings.Trim(p, "/"), "/") // <id>/versions/<ver>/plugin.zip
		if len(parts) == 1 {                              // 详情：目录项 + README + 审核过的版本
			for _, e := range f.entries {
				if e.ID == parts[0] {
					_ = json.NewEncoder(w).Encode(map[string]any{"id": e.ID, "name": e.Name, "version": e.Version,
						"readme":   "# 用法\n\n" + e.Name + "的说明正文",
						"versions": []any{map[string]any{"version": e.Version, "uploaded": "2026-12-07T10:00:00Z", "notes": "第一版", "status": "approved"}}})
					return
				}
			}
		}
		if len(parts) == 4 && parts[1] == "versions" && parts[3] == "plugin.zip" {
			if z, ok := f.zips[parts[0]+"@"+parts[2]]; ok {
				_, _ = w.Write(z)
				return
			}
		}
		http.NotFound(w, r)
	}))
	t.Cleanup(srv.Close)
	t.Setenv("HIRO_MARKET_API", srv.URL+"/api/plugins")
}

func marketManifest(ver string, acts ...string) map[string]any {
	exe, _ := os.Executable()
	return map[string]any{"id": "mk-demo", "name": "市场示例", "version": ver, "command": []string{exe}, "acts": acts}
}

func TestInstallFromMarketVerifiesSHA(t *testing.T) {
	t.Setenv("EXTPLUGIN_FAKE", "1")
	ctx := context.Background()
	mk := &fakeMarketPkgs{}
	mk.put(t, marketManifest("1.0.0"))
	mk.serve(t)
	reg := &pluginRegistry{}
	m := &Manager{Home: t.TempDir(), Reg: reg.r()}
	m.Load()
	defer m.Close()

	// 目录里的 sha256 和包对不上：不装、不留文件
	mk.badSHA = true
	if err := m.RefreshMarket(ctx); err != nil {
		t.Fatal(err)
	}
	if _, err := m.InstallFromMarket(ctx, "mk-demo"); err == nil || !strings.Contains(err.Error(), "校验") {
		t.Fatalf("sha256 不对应拒绝，得 %v", err)
	}
	if _, err := os.Stat(filepath.Join(m.dir(), "mk-demo")); err == nil {
		t.Fatal("校验失败还装上了")
	}
	if ents, _ := os.ReadDir(m.stagingDir()); len(ents) != 0 {
		t.Fatalf(".staging 留了东西：%v", ents)
	}

	// 对得上：装上，要同意才启用，来源记成 market
	mk.badSHA = false
	if err := m.RefreshMarket(ctx); err != nil {
		t.Fatal(err)
	}
	man, err := m.InstallFromMarket(ctx, "mk-demo")
	if err != nil || man.Version != "1.0.0" {
		t.Fatalf("装 %v %+v", err, man)
	}
	if reg.r().ByID("mk-demo") != nil {
		t.Fatal("没同意就启用了")
	}
	if src, ok := m.Source("mk-demo"); !ok || src.Type != "market" || src.Release != "1.0.0" {
		t.Fatalf("来源 %+v", src)
	}
	if _, err := m.InstallFromMarket(ctx, "nope"); err == nil || !strings.Contains(err.Error(), "市场里没有") {
		t.Fatalf("目录里没有的 id 应报错，得 %v", err)
	}

	// 市场上出了新版：检查更新走目录（不碰 GitHub），能更新过去
	mk.put(t, marketManifest("1.1.0", "run start daily"))
	n, err := m.CheckUpdates(ctx, true)
	if err != nil || n != 1 {
		t.Fatalf("检查更新 n=%d err=%v", n, err)
	}
	u, ok := m.PendingUpdate("mk-demo")
	if !ok || u.Version != "1.1.0" || u.Tag != "1.1.0" || len(u.AddActs) != 1 {
		t.Fatalf("更新提示 %+v", u)
	}
	if man, err := m.UpdatePlugin(ctx, "mk-demo", nil); err != nil || man.Version != "1.1.0" {
		t.Fatalf("更新 %v %+v", err, man)
	}
	if src, _ := m.Source("mk-demo"); src.Type != "market" || src.Release != "1.1.0" {
		t.Fatalf("更新后来源 %+v", src)
	}
	if _, ok := m.PendingUpdate("mk-demo"); ok {
		t.Fatal("更新后提示没清掉")
	}
}
