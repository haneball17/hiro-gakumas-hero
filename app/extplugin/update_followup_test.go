package extplugin

import (
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// PR #231 审阅意见的后续：检查更新时用户改了选择、两次检查同时跑、放回旧版本失败、退回时同意记录没写上。

// hookRT 在第一次请求发布列表时先跑 hook（造出「检查到一半，用户在界面上点了什么」）。
type hookRT struct {
	mu   sync.Mutex
	hook func()
}

func (h *hookRT) RoundTrip(req *http.Request) (*http.Response, error) {
	h.mu.Lock()
	hook := h.hook
	if strings.HasPrefix(req.URL.Path, "/repos/") {
		h.hook = nil
	}
	h.mu.Unlock()
	if hook != nil && strings.HasPrefix(req.URL.Path, "/repos/") {
		hook()
	}
	return http.DefaultTransport.RoundTrip(req)
}

// checkWhile 查一次更新，查到一半（发布列表的请求发出去之前）跑 during。
func checkWhile(t *testing.T, m *Manager, during func()) int {
	t.Helper()
	m.HTTP = &http.Client{Transport: &hookRT{hook: during}}
	defer func() { m.HTTP = nil }()
	n, err := m.CheckUpdates(ctx, true)
	if err != nil {
		t.Fatal(err)
	}
	return n
}

// 检查的时候用户跳过、固定、换了渠道：写结果时不能把这些选择盖掉。
func TestCheckRespectsChoicesMadeDuringCheck(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))

	if n := checkWhile(t, m, func() {
		if err := m.SkipVersion("demo", "0.2.0"); err != nil {
			t.Error(err)
		}
	}); n != 0 {
		t.Errorf("查的时候跳过了 0.2.0，不算有新版本：%d", n)
	}
	if u, ok := m.PendingUpdate("demo"); ok {
		t.Errorf("查的时候跳过的版本不再提示：%+v", u)
	}

	if err := m.SkipVersion("demo", ""); err != nil {
		t.Fatal(err)
	}
	if n := checkWhile(t, m, func() {
		if err := m.SetPinned("demo", true); err != nil {
			t.Error(err)
		}
	}); n != 0 {
		t.Errorf("查的时候固定了，不算有新版本：%d", n)
	}
	if u, ok := m.PendingUpdate("demo"); ok {
		t.Errorf("查的时候固定的插件不提示：%+v", u)
	}

	if err := m.SetPinned("demo", false); err != nil {
		t.Fatal(err)
	}
	if n := checkWhile(t, m, func() {
		if err := m.SetChannel("demo", ChannelPrerelease); err != nil {
			t.Error(err)
		}
	}); n != 0 {
		t.Errorf("查的时候换了渠道，旧渠道的结果不算：%d", n)
	}
	if u, ok := m.PendingUpdate("demo"); ok {
		t.Errorf("旧渠道查到的版本不提示：%+v", u)
	}

	// 查不到（限流）的时候用户固定了：不记成没查到，不用过一会儿再查
	if err := m.SetPinned("demo", false); err != nil {
		t.Fatal(err)
	}
	g.setDeny("/repos/", http.StatusForbidden)
	checkWhile(t, m, func() {
		if err := m.SetPinned("demo", true); err != nil {
			t.Error(err)
		}
	})
	if n := m.CheckFailures(); n != 0 {
		t.Errorf("查的时候固定了的插件不算没查到：%d", n)
	}
	g.setDeny("/repos/", 0)

	// 什么都没改：照常提示
	if err := m.SetPinned("demo", false); err != nil {
		t.Fatal(err)
	}
	if err := m.SetChannel("demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	if n := checkWhile(t, m, func() {}); n != 1 {
		t.Errorf("没改选择时照常提示：%d", n)
	}
}

// 检查的时候换了渠道：旧渠道没查到的原因不记、不算查过，下一次自动检查就按新渠道补查。
func TestCheckChannelSwitchDuringCheck(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	now := time.Date(2026, 11, 29, 10, 0, 0, 0, time.UTC)
	m.Now = func() time.Time { return now }
	if n, err := m.CheckUpdates(ctx, true); err != nil || n != 0 {
		t.Fatalf("先查一次（没有新版本）：%d %v", n, err)
	}
	checked := m.CheckedAt()

	// 限流时换了渠道：旧渠道的失败不记，卡片上不显示，也不按 30 分钟重查
	now = now.Add(time.Hour)
	g.setDeny("/repos/", http.StatusForbidden)
	checkWhile(t, m, func() {
		if err := m.SetChannel("demo", ChannelPrerelease); err != nil {
			t.Error(err)
		}
	})
	g.setDeny("/repos/", 0)
	if n := m.CheckFailures(); n != 0 {
		t.Errorf("旧渠道没查到的原因不算：%d", n)
	}
	if !m.CheckedAt().Equal(checked) {
		t.Errorf("按旧渠道查的不算查过：%v → %v", checked, m.CheckedAt())
	}

	// 查到了旧渠道的结果也一样：结果丢掉，检查时间不动
	if err := m.SetChannel("demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	g.add("me/demo", &fakeRel{Tag: "v0.2.0-rc.1", Pre: true, Manifest: demoManifest("0.2.0-rc.1"), Body: "预发布", Files: map[string]string{"main.txt": "rc"}})
	now = now.Add(time.Hour)
	if n := checkWhile(t, m, func() {
		if err := m.SetChannel("demo", ChannelPrerelease); err != nil {
			t.Error(err)
		}
	}); n != 0 {
		t.Errorf("旧渠道的结果不算：%d", n)
	}
	if !m.CheckedAt().Equal(checked) {
		t.Errorf("结果丢掉了不算查过：%v → %v", checked, m.CheckedAt())
	}

	// 下一次自动检查（不用等一天）按新渠道补查
	before := g.count("/repos/")
	now = now.Add(time.Hour)
	if n, err := m.CheckUpdates(ctx, false); err != nil || n != 1 || g.count("/repos/") == before {
		t.Fatalf("下一次自动检查要按新渠道补查：%d %v", n, err)
	}
	if u, ok := m.PendingUpdate("demo"); !ok || u.Version != "0.2.0-rc.1" {
		t.Errorf("新渠道查到预发布：%+v %v", u, ok)
	}
	if !m.CheckedAt().Equal(now) {
		t.Errorf("补查完记检查时间：%v", m.CheckedAt())
	}
}

// 后台自动查和手动查排队：第二次要等第一次写完结果才开始。
func TestCheckUpdatesSerialized(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	done := make(chan struct{})
	overlapped := false
	m.HTTP = &http.Client{Transport: &hookRT{hook: func() {
		go func() {
			defer close(done)
			_, _ = m.CheckUpdates(ctx, true)
		}()
		select {
		case <-done:
			overlapped = true
		case <-time.After(300 * time.Millisecond):
		}
	}}}
	if _, err := m.CheckUpdates(ctx, true); err != nil {
		t.Fatal(err)
	}
	<-done
	if overlapped {
		t.Error("第一次还没查完，第二次就查完了")
	}
	if u, ok := m.PendingUpdate("demo"); !ok || u.Version != "0.2.0" {
		t.Errorf("两次都查完以后照常提示：%+v", u)
	}
}

// 来源记录没写上、旧版本也没能放回时，不说「已放回」，告诉用户旧版本在哪；下次启动放回。
func TestUpdateRestoreFailureReported(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	plugins := filepath.Join(m.Home, "plugins")
	// sources.json 的临时文件位置是个目录：来源记录写不上
	tmp := filepath.Join(plugins, "sources.json.tmp")
	if err := os.MkdirAll(tmp, 0o755); err != nil {
		t.Fatal(err)
	}
	n := failRename(t, func(from, to string) bool {
		return strings.Contains(from, "/.backup/demo-0.1.0") && intoPlugin(from, to)
	})
	_, err := m.UpdatePlugin(ctx, "demo", nil)
	if err == nil || *n == 0 {
		t.Fatalf("来源记录没写上要报错：%v（放回失败 %d 次）", err, *n)
	}
	if msg := err.Error(); strings.Contains(msg, "已放回旧版本") || !strings.Contains(msg, ".backup/demo-0.1.0") {
		t.Errorf("没放回就不能说已放回，要写明旧版本在哪：%s", msg)
	}
	if readVersion(t, filepath.Join(plugins, ".backup", "demo-0.1.0")) != "0.1.0" {
		t.Error("旧版本要留在备份里")
	}

	// 下次启动时放回
	resetRename()
	_ = os.RemoveAll(tmp)
	m2 := &Manager{Home: m.Home, Reg: &plugin.Registry{}, GOOS: "linux", GOARCH: "amd64", AppVersion: "0.2.0"}
	m2.Load()
	t.Cleanup(m2.Close)
	if readVersion(t, filepath.Join(plugins, "demo")) != "0.1.0" {
		t.Error("下次启动时放回旧版本")
	}

}

// 来源记录没写上、旧版本放回成功时照旧说已放回，旧版本照样启用。
func TestUpdateSourceSaveFailureRestores(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	if err := os.MkdirAll(filepath.Join(m.Home, "plugins", "sources.json.tmp"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err == nil || !strings.Contains(err.Error(), "已放回旧版本") {
		t.Errorf("放回成功要说已放回：%v", err)
	}
	if readVersion(t, filepath.Join(m.Home, "plugins", "demo")) != "0.1.0" || m.Reg.ByID("demo") == nil {
		t.Error("旧版本照样启用")
	}
}

// 退回时更新前的同意记录没写上：报错，来源记录里的 PrevApproval 留着；重新同意后照常启用。
func TestRollbackApprovalSaveFailureKeepsPrev(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0", "run start daily", "run start hajime")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("demo"); err != nil {
		t.Fatal(err)
	}
	approved := filepath.Join(m.Home, "plugins", "approved.json")
	if err := os.Chmod(approved, 0o400); err != nil {
		t.Fatal(err)
	}
	if f, err := os.OpenFile(approved, os.O_WRONLY, 0); err == nil {
		_ = f.Close()
		_ = os.Chmod(approved, 0o600)
		t.Skip("这个系统上只读文件挡不住写入")
	}
	got, err := m.Rollback("demo", nil)
	_ = os.Chmod(approved, 0o600)
	if err == nil {
		t.Fatalf("同意记录没写上要报错：%v", got)
	}
	if got == nil || got.Version != "0.1.0" || !strings.Contains(err.Error(), "同意记录没写上") {
		t.Fatalf("已退回，同意记录没写上要说出来：%v %v", got, err)
	}
	if src, _ := m.Source("demo"); src.PrevApproval == nil || src.PrevApproval.Version != "0.1.0" {
		t.Errorf("同意记录没写上时 PrevApproval 要留着：%+v", src.PrevApproval)
	}
	if _, approvedNow, on := m.State("demo"); approvedNow || on {
		t.Error("同意记录没写上时不能按新版本的同意启用旧版本")
	}
	if err := m.Approve("demo"); err != nil {
		t.Fatal(err)
	}
	if _, approvedNow, on := m.State("demo"); !approvedNow || !on {
		t.Error("重新同意后启用")
	}
}

// 同一轮里一个插件换了渠道、另一个被限流：保留限流的 30 分钟退避，不因为换渠道立刻再查（#239 复审）
func TestChannelSwitchKeepsRateLimitBackoff(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	other := demoManifest("0.1.0")
	other["id"], other["name"] = "demo2", "示例插件二"
	g.add("me/demo2", rel("v0.1.0", other))
	if _, err := m.InstallFromGitHub(ctx, "me/demo2", ChannelStable); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("demo2"); err != nil {
		t.Fatal(err)
	}
	now := time.Date(2026, 11, 29, 10, 0, 0, 0, time.UTC)
	m.Now = func() time.Time { return now }
	g.setDeny("/repos/me/demo2/", http.StatusForbidden)
	checkWhile(t, m, func() {
		if err := m.SetChannel("demo", ChannelPrerelease); err != nil {
			t.Error(err)
		}
	})
	if want := now.Add(retryAfter); !m.updates.RetryAt.Equal(want) {
		t.Errorf("还有插件被限流时按 30 分钟退避：RetryAt=%v，要 %v", m.updates.RetryAt, want)
	}
	if n := m.CheckFailures(); n != 1 {
		t.Errorf("被限流的那个要记下：%d", n)
	}
}
