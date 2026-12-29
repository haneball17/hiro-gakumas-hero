package extplugin

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

const marketBody = `{"plugins":[{"id":"demo-advisor","name":"示例出牌","description":"总选第一个","author":"alice","category":"exam",
"tier":"community","version":"1.2.0","updated":"2026-12-07T10:00:00Z","sha256":"abc","size":10,
"manifest":{"id":"demo-advisor","name":"示例出牌","version":"1.2.0","contributes":{"advisors":[{"kind":"exam_advisor","modes":["hif"]}]}},
"rating":{"avg":4.5,"count":2},"downloads":12}],"blocked":[]}`

// fakeMarket：假的市场目录服务；etag 一样时回 304
func fakeMarket(t *testing.T, body *atomic.Value, hits *atomic.Int32) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		b := body.Load().(string)
		etag := `"` + string(rune('a'+len(b)%26)) + `"`
		if r.Header.Get("If-None-Match") == etag {
			w.WriteHeader(http.StatusNotModified)
			return
		}
		w.Header().Set("ETag", etag)
		_, _ = w.Write([]byte(b))
	}))
	t.Cleanup(srv.Close)
	t.Setenv("HIRO_MARKET_API", srv.URL+"/api/plugins")
	return srv
}

func TestMarketFetchCacheETag(t *testing.T) {
	var body atomic.Value
	body.Store(marketBody)
	var hits atomic.Int32
	srv := fakeMarket(t, &body, &hits)
	home := t.TempDir()
	m := &Manager{Home: home, Reg: (&pluginRegistry{}).r()}
	m.Load()
	if err := m.RefreshMarket(context.Background()); err != nil {
		t.Fatal(err)
	}
	st := m.Market()
	if len(st.Entries) != 1 || st.Entries[0].ID != "demo-advisor" || st.Entries[0].Rating.Avg != 4.5 || st.Entries[0].Downloads != 12 ||
		len(st.Entries[0].Manifest.Contributes.Advisors) != 1 || st.Err != "" {
		t.Fatalf("目录读得不对：%+v", st)
	}
	if _, err := os.Stat(filepath.Join(home, "plugins", "market.json")); err != nil {
		t.Fatal("目录没落盘")
	}
	first := st.FetchedAt
	// 第二次：带 If-None-Match，服务回 304，照旧用缓存
	if err := m.RefreshMarket(context.Background()); err != nil {
		t.Fatal(err)
	}
	if st := m.Market(); len(st.Entries) != 1 || st.FetchedAt.Before(first) {
		t.Fatalf("304 后目录不对：%+v", st)
	}
	// 服务挂了：报错但目录还在
	srv.Close()
	if err := m.RefreshMarket(context.Background()); err == nil {
		t.Fatal("连不上应报错")
	}
	if st := m.Market(); len(st.Entries) != 1 || st.Err == "" {
		t.Fatalf("连不上时应保留缓存并带错误：%+v", st)
	}
	// 重启后（新 Manager）离线也能读到上次的目录
	m2 := &Manager{Home: home, Reg: (&pluginRegistry{}).r()}
	m2.Load()
	if st := m2.Market(); len(st.Entries) != 1 || st.FetchedAt.IsZero() {
		t.Fatalf("重启后读不到缓存：%+v", st)
	}
	if hits.Load() != 2 {
		t.Fatalf("服务应被打 2 次，得 %d", hits.Load())
	}
}

func TestMarketBlockedDisablesInstalled(t *testing.T) {
	t.Setenv("EXTPLUGIN_FAKE", "1")
	var body atomic.Value
	body.Store(`{"plugins":[],"blocked":[]}`)
	var hits atomic.Int32
	fakeMarket(t, &body, &hits)
	home := t.TempDir()
	reg := &pluginRegistry{}
	m := &Manager{Home: home, Reg: reg.r()}
	m.Load()
	if _, err := m.Install(fakeManifest(t).Dir); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("demo"); err != nil || reg.r().ByID("demo") == nil {
		t.Fatalf("同意后要启用：%v", err)
	}
	body.Store(`{"plugins":[],"blocked":[{"id":"demo","reason":"会上传存档"}]}`)
	if err := m.RefreshMarket(context.Background()); err != nil {
		t.Fatal(err)
	}
	if reg.r().ByID("demo") != nil {
		t.Fatal("被市场屏蔽的插件要停用")
	}
	if why := m.Blocked("demo"); !strings.Contains(why, "会上传存档") {
		t.Fatalf("停用原因要写屏蔽原因：%q", why)
	}
	m.Close()
}

func TestMarketURLTrusted(t *testing.T) {
	t.Setenv("HIRO_MARKET_API", "")
	if got := marketAPI(); got != "https://gakumas.wiki/api/plugins" {
		t.Fatalf("缺省市场地址 %q", got)
	}
	for raw, want := range map[string]bool{"https://gakumas.wiki/api/plugins/x/versions/1.0.0/plugin.zip": true,
		"http://gakumas.wiki/api/plugins": false, "https://evil.example/api/plugins": false} {
		if got := trustedMarketURL(raw); got != want {
			t.Errorf("%s 可信=%v，应 %v", raw, got, want)
		}
	}
}
