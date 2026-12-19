package extplugin

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

var ctx = context.Background()

func installErr(t *testing.T, r *fakeRel, want string) {
	t.Helper()
	g := newFakeGH(t)
	g.add("me/demo", r)
	m := ghManager(t)
	_, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable)
	if err == nil || !strings.Contains(err.Error(), want) {
		t.Fatalf("要因为「%s」拒绝，得到 %v", want, err)
	}
	if _, err := os.Stat(filepath.Join(m.Home, "plugins", "demo")); !os.IsNotExist(err) {
		t.Error("拒绝了却装上了")
	}
	if entries, _ := os.ReadDir(filepath.Join(m.Home, "plugins", ".staging")); len(entries) != 0 {
		t.Errorf("临时目录没清掉：%v", entries)
	}
}

func TestInstallFromGitHub(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	man, err := m.InstallFromGitHub(ctx, "https://github.com/me/demo", ChannelStable)
	if err != nil {
		t.Fatal(err)
	}
	if man.Version != "0.1.0" || m.Reg.ByID("demo") != nil {
		t.Fatalf("装上的 %+v；没同意之前不该启用", man)
	}
	b, err := os.ReadFile(filepath.Join(m.Home, "plugins", "demo", "main.txt"))
	if err != nil || string(b) != "代码 v0.1.0" {
		t.Fatalf("包里的文件：%q %v", b, err)
	}
	src, ok := m.Source("demo")
	if !ok || src.Type != "github" || src.Repo != "me/demo" || src.Channel != ChannelStable || src.Release != "v0.1.0" || src.InstalledAt == "" {
		t.Fatalf("来源记录：%+v", src)
	}
	var onDisk map[string]Source
	readJSON(filepath.Join(m.Home, "plugins", "sources.json"), &onDisk)
	if onDisk["demo"].Repo != "me/demo" {
		t.Errorf("sources.json：%+v", onDisk)
	}
	if err := m.Approve("demo"); err != nil || m.Reg.ByID("demo") == nil {
		t.Fatalf("同意后要启用：%v", err)
	}
}

func TestInstallFromGitHubRejects(t *testing.T) {
	t.Run("包里的清单和单独那份不一样", func(t *testing.T) {
		r := rel("v0.1.0", demoManifest("0.1.0"))
		r.Inner = demoManifest("0.1.0", "run start daily", "run start hajime")
		installErr(t, r, "不一样")
	})
	t.Run("版本号和标签对不上", func(t *testing.T) {
		installErr(t, rel("v0.1.1", demoManifest("0.1.0")), "对不上")
	})
	t.Run("requires.hiro 不满足", func(t *testing.T) {
		man := demoManifest("0.1.0")
		man["requires"] = map[string]any{"hiro": ">=0.3.0"}
		installErr(t, rel("v0.1.0", man), "需要初星助手 ≥ 0.3.0，现在是 0.2.0")
	})
	t.Run("zip 里有 ../", func(t *testing.T) {
		r := rel("v0.1.0", demoManifest("0.1.0"))
		r.Extra = []zipEntry{{name: "../evil.txt", body: "x"}}
		installErr(t, r, "指向目录外的路径")
	})
	t.Run("zip 里有绝对路径", func(t *testing.T) {
		r := rel("v0.1.0", demoManifest("0.1.0"))
		r.Extra = []zipEntry{{name: "/tmp/evil.txt", body: "x"}}
		installErr(t, r, "指向目录外的路径")
	})
	t.Run("zip 里有符号链接", func(t *testing.T) {
		r := rel("v0.1.0", demoManifest("0.1.0"))
		r.Extra = []zipEntry{{name: "link", body: "/etc/passwd", symlink: true}}
		installErr(t, r, "符号链接")
	})
	t.Run("没有校验信息", func(t *testing.T) {
		r := rel("v0.1.0", demoManifest("0.1.0"))
		r.NoDigest = true
		installErr(t, r, "没有校验信息")
	})
	t.Run("校验不对", func(t *testing.T) {
		r := rel("v0.1.0", demoManifest("0.1.0"))
		r.BadSum = true
		installErr(t, r, "校验不对")
	})
	t.Run("没有 plugin.json", func(t *testing.T) {
		r := rel("v0.1.0", nil)
		r.Inner = demoManifest("0.1.0")
		installErr(t, r, "没有 plugin.json")
	})
	t.Run("没有包", func(t *testing.T) {
		r := rel("v0.1.0", demoManifest("0.1.0"))
		r.NoZip = true
		installErr(t, r, "没有 plugin.zip")
	})
	t.Run("清单不合法", func(t *testing.T) {
		man := demoManifest("0.1.0", "confirm p1")
		installErr(t, rel("v0.1.0", man), "不允许")
	})
	t.Run("仓库名不对", func(t *testing.T) {
		m := ghManager(t)
		if _, err := m.InstallFromGitHub(ctx, "../../etc", ChannelStable); err == nil {
			t.Error("仓库名不对应报错")
		}
	})
	t.Run("仓库不存在", func(t *testing.T) {
		newFakeGH(t)
		m := ghManager(t)
		if _, err := m.InstallFromGitHub(ctx, "me/nothing", ChannelStable); err == nil || !strings.Contains(err.Error(), "找不到") {
			t.Errorf("仓库不存在：%v", err)
		}
	})
}

func TestInstallWithSHA256SUMS(t *testing.T) {
	g := newFakeGH(t)
	r := rel("v0.1.0", demoManifest("0.1.0"))
	r.NoDigest, r.Sums = true, true
	g.add("me/demo", r)
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatalf("没有 digest 时用 SHA256SUMS.txt：%v", err)
	}
}

func TestPlatformPackage(t *testing.T) {
	g := newFakeGH(t)
	r := rel("v0.1.0", demoManifest("0.1.0"))
	linux := demoManifest("0.1.0")
	linux["command"] = []string{"bin/run"}
	r.Platform = map[string]map[string]any{"linux-amd64": linux, "windows-amd64": demoManifest("0.1.0")}
	g.add("me/demo", r)
	m := ghManager(t)
	man, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(man.Command, []string{"bin/run"}) {
		t.Fatalf("要用本平台的包：%v", man.Command)
	}
	st, err := os.Stat(filepath.Join(m.Home, "plugins", "demo", "bin", "run"))
	if err != nil || !st.Mode().IsRegular() || st.Size() == 0 {
		t.Fatalf("缺少可执行文件：%v %v", st, err)
	}
	if runtime.GOOS != "windows" && st.Mode().Perm()&0o100 == 0 {
		t.Errorf("要保留可执行位：%v %v", st, err)
	}
	// 平台包里除了 command 还改了别的：拒
	g2 := newFakeGH(t)
	r2 := rel("v0.1.0", demoManifest("0.1.0"))
	bad := demoManifest("0.1.0", "run start hajime")
	r2.Platform = map[string]map[string]any{"linux-amd64": bad}
	g2.add("me/demo", r2)
	m2 := ghManager(t)
	if _, err := m2.InstallFromGitHub(ctx, "me/demo", ChannelStable); err == nil || !strings.Contains(err.Error(), "只许 command 不同") {
		t.Errorf("平台包清单不一致要拒：%v", err)
	}
}

func TestChannelAndDraft(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	pre := rel("v0.2.0-rc.1", demoManifest("0.2.0-rc.1"))
	pre.Pre = true
	g.add("me/demo", pre)
	draft := rel("v0.3.0", demoManifest("0.3.0"))
	draft.Draft = true
	g.add("me/demo", draft)
	m := ghManager(t)
	man, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable)
	if err != nil || man.Version != "0.1.0" {
		t.Fatalf("正式版渠道不要预发布和草稿：%v %v", man, err)
	}
	if n, err := m.CheckUpdates(ctx, true); err != nil || n != 0 {
		t.Fatalf("正式版渠道不提示预发布：%d %v", n, err)
	}
	if err := m.SetChannel("demo", ChannelPrerelease); err != nil {
		t.Fatal(err)
	}
	if n, err := m.CheckUpdates(ctx, true); err != nil || n != 1 {
		t.Fatalf("预发布渠道：%d %v", n, err)
	}
	if u, ok := m.PendingUpdate("demo"); !ok || u.Version != "0.2.0-rc.1" || !u.Prerelease {
		t.Errorf("新版本：%+v", u)
	}
	m2 := ghManager(t)
	if man, err := m2.InstallFromGitHub(ctx, "me/demo", ChannelPrerelease); err != nil || man.Version != "0.2.0-rc.1" {
		t.Errorf("装预发布：%v %v", man, err)
	}
}

func TestCheckUpdatesThrottleSkipPin(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	now := time.Date(2026, 11, 29, 10, 0, 0, 0, time.UTC)
	m.Now = func() time.Time { return now }
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("demo"); err != nil {
		t.Fatal(err)
	}
	if n, _ := m.CheckUpdates(ctx, false); n != 0 {
		t.Fatal("没有新版本")
	}
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0", "run start daily", "run start hajime")))
	before := g.count("/repos/")
	now = now.Add(time.Hour)
	if n, _ := m.CheckUpdates(ctx, false); n != 0 || g.count("/repos/") != before {
		t.Fatal("一天内不该再查")
	}
	if n, err := m.CheckUpdates(ctx, true); err != nil || n != 1 {
		t.Fatalf("手动检查不受节流：%d %v", n, err)
	}
	u, _ := m.PendingUpdate("demo")
	if u.Version != "0.2.0" || !slices.Equal(u.AddActs, []string{"run start hajime"}) || !u.Reapprove || u.Notes == "" {
		t.Errorf("新版本和权限变化：%+v", u)
	}
	// 记在 updates.json（重启后还在）
	m2 := &Manager{Home: m.Home, Reg: &plugin.Registry{}}
	m2.Load()
	if u, ok := m2.PendingUpdate("demo"); !ok || u.Version != "0.2.0" {
		t.Errorf("updates.json：%+v", u)
	}
	if got := m2.CheckedAt(); !got.Equal(now) {
		t.Errorf("检查时间 %v", got)
	}
	// 一天后自动检查会再查
	now = now.Add(25 * time.Hour)
	before = g.count("/repos/")
	if _, err := m.CheckUpdates(ctx, false); err != nil || g.count("/repos/") == before {
		t.Error("过了一天要再查")
	}
	// 跳过这个版本
	if err := m.SkipVersion("demo", "0.2.0"); err != nil {
		t.Fatal(err)
	}
	if _, ok := m.PendingUpdate("demo"); ok {
		t.Error("跳过后不再提示")
	}
	if n, _ := m.CheckUpdates(ctx, true); n != 0 {
		t.Error("跳过的版本检查时也不提示")
	}
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	if n, _ := m.CheckUpdates(ctx, true); n != 1 {
		t.Error("跳过的是 0.2.0，0.3.0 照样提示")
	}
	// 固定
	if err := m.SetPinned("demo", true); err != nil {
		t.Fatal(err)
	}
	if _, ok := m.PendingUpdate("demo"); ok {
		t.Error("固定后不提示")
	}
	before = g.count("/repos/")
	if n, _ := m.CheckUpdates(ctx, true); n != 0 || g.count("/repos/") != before {
		t.Error("固定的插件不去查")
	}
	// 本机文件夹装的不查
	if err := m.SetPinned("demo", false); err != nil {
		t.Fatal(err)
	}
}

func TestLocalInstallNotChecked(t *testing.T) {
	g := newFakeGH(t)
	m := ghManager(t)
	if _, err := m.Install(fakeManifest(t).Dir); err != nil {
		t.Fatal(err)
	}
	if src, _ := m.Source("demo"); src.Type != "local" || src.Path == "" {
		t.Fatalf("本机文件夹的来源：%+v", src)
	}
	if n, err := m.CheckUpdates(ctx, true); err != nil || n != 0 || g.count("/") != 0 {
		t.Errorf("本机文件夹装的不查更新：%d %v", n, err)
	}
	if err := m.SetPinned("demo", true); err == nil {
		t.Error("本机装的不能固定")
	}
}

// 更新：运行时文件搬过去、数据目录不动、权限没变就直接启用、留备份。
func TestUpdateKeepsRuntimeFilesAndApproval(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("demo"); err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(m.Home, "plugins", "demo")
	// 插件运行时写在自己目录里的设置，和 HIRO_PLUGIN_DATA 里的数据
	_ = os.MkdirAll(filepath.Join(dir, "cache"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "settings.json"), []byte(`{"a":1}`), 0o600)
	_ = os.WriteFile(filepath.Join(dir, "cache", "x.bin"), []byte("x"), 0o600)
	_ = os.WriteFile(filepath.Join(dir, "main.txt"), []byte("被插件改过的包文件"), 0o600)
	data := filepath.Join(m.Home, "plugin-data", "demo")
	_ = os.WriteFile(filepath.Join(data, "keep.txt"), []byte("数据"), 0o600)

	r2 := rel("v0.2.0", demoManifest("0.2.0"))
	r2.Files = map[string]string{"main.txt": "代码 v0.2.0", "new.txt": "新文件"}
	g.add("me/demo", r2)
	got, err := m.UpdatePlugin(ctx, "demo", nil)
	if err != nil {
		t.Fatal(err)
	}
	if got.Version != "0.2.0" || m.Reg.ByID("demo") == nil {
		t.Fatalf("权限没变，更新后要直接启用：%+v", got)
	}
	read := func(p string) string { b, _ := os.ReadFile(filepath.Join(dir, p)); return string(b) }
	if read("main.txt") != "代码 v0.2.0" || read("new.txt") != "新文件" {
		t.Error("新包里的文件以新包为准")
	}
	if read("settings.json") != `{"a":1}` || read("cache/x.bin") != "x" {
		t.Error("旧目录里插件自己写的文件要搬过去")
	}
	if b, _ := os.ReadFile(filepath.Join(data, "keep.txt")); string(b) != "数据" {
		t.Error("HIRO_PLUGIN_DATA 不动")
	}
	if m.Backup("demo") != "0.1.0" {
		t.Errorf("要留 0.1.0 的备份：%q", m.Backup("demo"))
	}
	if src, _ := m.Source("demo"); src.Release != "v0.2.0" || src.PrevApproval == nil {
		t.Errorf("来源记录：%+v", src)
	}
	// 再更新一次只留最近一个备份
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	entries, _ := os.ReadDir(filepath.Join(m.Home, "plugins", ".backup"))
	if len(entries) != 1 || entries[0].Name() != "demo-0.2.0" {
		t.Errorf("只留最近一个备份：%v", entries)
	}
	if read("settings.json") != `{"a":1}` {
		t.Error("第二次更新也要带上设置")
	}
}

func TestUpdatePermissionIncreaseNeedsApproval(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	_ = m.Approve("demo")
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0", "run start daily", "run start hajime")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	if installed, approved, on := m.State("demo"); !installed || approved || on {
		t.Fatalf("权限变多：要停在「要的权限变了」：installed %v approved %v on %v", installed, approved, on)
	}
	if err := m.Approve("demo"); err != nil || m.Reg.ByID("demo") == nil {
		t.Fatalf("重新同意后启用：%v", err)
	}
}

func TestUpdateCommandChangeNeedsApproval(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	_ = m.Approve("demo")
	next := demoManifest("0.2.0")
	next["command"] = []string{"sh", "other.sh"}
	g.add("me/demo", rel("v0.2.0", next))
	if n, _ := m.CheckUpdates(ctx, true); n != 1 {
		t.Fatal("要查到新版本")
	}
	if u, _ := m.PendingUpdate("demo"); !u.NewCommand || !u.Reapprove {
		t.Errorf("换了启动命令要写出来：%+v", u)
	}
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	if _, approved, on := m.State("demo"); approved || on {
		t.Error("换了启动命令，要重新同意才启用")
	}
}

func TestUpdateWebPanelChangeNeedsApproval(t *testing.T) {
	man := fakeManifest(t)
	ap := approvalFor(man)
	if !ap.Covers(man) {
		t.Fatal("同一份清单要算同意过")
	}
	man.Contributes.Panels = append(man.Contributes.Panels, Panel{Route: "w", Kind: "web", File: "web/index.html"})
	if ap.Covers(man) {
		t.Error("换了网页面板要重新同意")
	}
	man2 := fakeManifest(t)
	man2.Command = []string{"other"}
	if ap.Covers(man2) {
		t.Error("换了启动命令要重新同意")
	}
}

func TestLegacyApprovalBackfilled(t *testing.T) {
	t.Setenv("EXTPLUGIN_FAKE", "1")
	home := t.TempDir()
	src := fakeManifest(t).Dir
	m := &Manager{Home: home, Reg: &plugin.Registry{}}
	t.Cleanup(m.Close)
	if _, err := m.Install(src); err != nil {
		t.Fatal(err)
	}
	// 老版本写的同意记录：没有 command / web
	legacy := map[string]any{"demo": map[string]any{"version": "0.1.0", "acts": []string{"run start daily"}, "tools": true, "context": true}}
	b, _ := json.Marshal(legacy)
	if err := os.WriteFile(filepath.Join(home, "plugins", "approved.json"), b, 0o600); err != nil {
		t.Fatal(err)
	}
	m.Load()
	if m.Reg.ByID("demo") != nil {
		t.Fatal("启动以后的载入不补老记录（补记只在程序启动时做）")
	}
	// 重启：第一次载入时补上
	m2 := &Manager{Home: home, Reg: &plugin.Registry{}}
	t.Cleanup(m2.Close)
	m2.Load()
	if m2.Reg.ByID("demo") == nil {
		t.Fatal("老的同意记录照样启用，不额外弹同意")
	}
	var after map[string]Approval
	readJSON(filepath.Join(home, "plugins", "approved.json"), &after)
	if ap := after["demo"]; len(ap.Command) == 0 || !ap.Tools || !ap.Context {
		t.Errorf("要按当前清单补上启动命令：%+v", ap)
	}
}

func TestRequiresBlocksLoad(t *testing.T) {
	t.Setenv("EXTPLUGIN_FAKE", "1")
	home := t.TempDir()
	dir := t.TempDir()
	man := demoManifest("0.1.0")
	man["requires"] = map[string]any{"hiro": ">=0.3.0"}
	writeManifest(t, dir, man)
	m := &Manager{Home: home, Reg: &plugin.Registry{}}
	t.Cleanup(m.Close)
	if _, err := m.Install(dir); err != nil { // 开发构建（版本空）照装
		t.Fatal(err)
	}
	if err := m.Approve("demo"); err != nil || m.Reg.ByID("demo") == nil {
		t.Fatal(err)
	}
	m.AppVersion = "0.2.0"
	m.Load()
	if m.Reg.ByID("demo") != nil || m.Blocked("demo") != "需要初星助手 ≥ 0.3.0，现在是 0.2.0" {
		t.Errorf("版本不够不启用、写明原因：%q", m.Blocked("demo"))
	}
	if err := m.Approve("demo"); err == nil {
		t.Error("版本不够时同意也不启用")
	}
	if _, err := m.Install(dir); err == nil || !strings.Contains(err.Error(), "需要初星助手") {
		t.Errorf("版本不够不装：%v", err)
	}
}

func TestUpdateRefusedWhileJobLive(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	h := plugintest.New(nil)
	h.Live = "j1"
	if _, err := m.UpdatePlugin(ctx, "demo", h); !errors.Is(err, ErrLiveJob) {
		t.Fatalf("有局在跑时不更新：%v", err)
	}
	h.Live = ""
	if _, err := m.UpdatePlugin(ctx, "demo", h); err != nil {
		t.Fatal(err)
	}
	h.Live = "j2"
	if _, err := m.Rollback("demo", h); !errors.Is(err, ErrLiveJob) {
		t.Fatalf("有局在跑时不回退：%v", err)
	}
}

// 失败（下载、校验）时旧版本照旧、照样启用。
func TestUpdateFailureKeepsOldVersion(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	_ = m.Approve("demo")
	bad := rel("v0.2.0", demoManifest("0.2.0"))
	bad.BadSum = true
	g.add("me/demo", bad)
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err == nil || !strings.Contains(err.Error(), "校验不对") {
		t.Fatalf("校验不对要失败：%v", err)
	}
	if installed, approved, on := m.State("demo"); !installed || !approved || !on {
		t.Error("失败后旧版本照旧启用")
	}
	if b, _ := os.ReadFile(filepath.Join(m.Home, "plugins", "demo", "main.txt")); string(b) != "代码 v0.1.0" {
		t.Errorf("旧版本的文件：%q", b)
	}
	if m.Backup("demo") != "" {
		t.Error("没换就不该有备份")
	}
	// 换目录那一步失败（plugins 目录不让改）：恢复旧版本
	good := rel("v0.3.0", demoManifest("0.3.0"))
	g.add("me/demo", good)
	plugins := filepath.Join(m.Home, "plugins")
	_ = os.MkdirAll(filepath.Join(plugins, ".backup"), 0o755)
	_ = os.Chmod(plugins, 0o500)
	_, err := m.UpdatePlugin(ctx, "demo", nil)
	_ = os.Chmod(plugins, 0o755)
	if err == nil {
		t.Skip("这个系统上 chmod 挡不住改名")
	}
	if installed, _, on := m.State("demo"); !installed || !on {
		t.Errorf("换目录失败后旧版本照旧：%v", err)
	}
}

func TestRollback(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	_ = m.Approve("demo")
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0", "run start daily", "run start hajime")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	_ = m.Approve("demo") // 新版本多要的权限也同意了
	dir := filepath.Join(m.Home, "plugins", "demo")
	_ = os.WriteFile(filepath.Join(dir, "settings.json"), []byte("新设置"), 0o600)
	got, err := m.Rollback("demo", nil)
	if err != nil {
		t.Fatal(err)
	}
	if got.Version != "0.1.0" || m.Reg.ByID("demo") == nil {
		t.Fatalf("退回后要按更新前的同意启用：%+v", got)
	}
	if b, _ := os.ReadFile(filepath.Join(dir, "settings.json")); string(b) != "新设置" {
		t.Error("退回时运行时文件也要搬回去")
	}
	src, _ := m.Source("demo")
	if src.Skip != "0.2.0" || src.Release != "v0.1.0" {
		t.Errorf("退回后把新版本记成跳过：%+v", src)
	}
	if n, _ := m.CheckUpdates(ctx, true); n != 0 {
		t.Error("跳过的版本不再提示")
	}
	if m.Backup("demo") != "" {
		t.Error("退回后没有更早的备份")
	}
	if _, err := m.Rollback("demo", nil); err == nil {
		t.Error("没有备份时不能退回")
	}
}

func TestUninstallRemovesEverything(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	_ = m.Approve("demo")
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	_, _ = m.CheckUpdates(ctx, true)
	data := filepath.Join(m.Home, "plugin-data", "demo")
	_ = os.WriteFile(filepath.Join(data, "keep.txt"), []byte("数据"), 0o600)
	if err := m.Remove("demo"); err != nil {
		t.Fatal(err)
	}
	var aps map[string]Approval
	var srcs map[string]Source
	var ups updateState
	readJSON(filepath.Join(m.Home, "plugins", "approved.json"), &aps)
	readJSON(filepath.Join(m.Home, "plugins", "sources.json"), &srcs)
	readJSON(filepath.Join(m.Home, "plugins", "updates.json"), &ups)
	if _, ok := aps["demo"]; ok {
		t.Error("同意记录没删")
	}
	if _, ok := srcs["demo"]; ok {
		t.Error("来源记录没删")
	}
	if _, ok := ups.Plugins["demo"]; ok {
		t.Error("检查结果没删")
	}
	if entries, _ := os.ReadDir(filepath.Join(m.Home, "plugins", ".backup")); len(entries) != 0 {
		t.Errorf("备份没删：%v", entries)
	}
	if _, err := os.Stat(filepath.Join(data, "keep.txt")); err != nil {
		t.Error("Remove 留着插件数据")
	}
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	if err := m.Uninstall("demo", true); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(data); !os.IsNotExist(err) {
		t.Error("选了一起删时插件数据要删掉")
	}
}

func TestPluginDataEnv(t *testing.T) {
	env := pluginEnv("/home", "demo")
	if !slices.Contains(env, "HIRO_PLUGIN_DATA="+filepath.Join("/home", "plugin-data", "demo")) {
		t.Errorf("环境里要有 HIRO_PLUGIN_DATA：%v", env)
	}
}

func TestBackupNamesDontCollide(t *testing.T) {
	if !ownsName("demo-0.1.0", "demo") || !ownsName("demo-0.1.0-rc.1", "demo") || !ownsName("demo-0.2.0.rollback", "demo") {
		t.Error("demo 自己的")
	}
	if ownsName("demo-x-0.1.0", "demo") || ownsName("demo", "demo") || ownsName("demox-0.1.0", "demo") {
		t.Error("别的插件的不能当成 demo 的")
	}
}

func TestOfficialListShipsEmptyAndMatchesRepo(t *testing.T) {
	repo, err := os.ReadFile(filepath.Join("..", "..", "plugins", "official.json"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(string(repo)) != strings.TrimSpace(string(officialJSON)) {
		t.Error("app/extplugin/official.json 要和仓库 plugins/official.json 一样")
	}
	list, err := parseOfficial(officialJSON)
	if err != nil || len(list) != 0 {
		t.Errorf("第一版官方清单是空的：%v %v", list, err)
	}
	got, _ := parseOfficial([]byte(`[{"id":"ok","name":"好","repo":"me/ok"},{"id":"Bad","name":"x","repo":"me/x"},{"id":"plan","name":"x","repo":"me/x"},{"id":"y","name":"y","repo":"no"}]`))
	if len(got) != 1 || got[0].ID != "ok" {
		t.Errorf("认不出的项丢掉：%+v", got)
	}
}

func TestOfficialFetchedOnCheck(t *testing.T) {
	g := newFakeGH(t)
	g.blob[g.srv.URL+"/official.json"] = []byte(`[{"id":"demo","name":"示例插件","repo":"me/demo","description":"说明","maintainer":"me"}]`)
	m := ghManager(t)
	if len(m.Official()) != 0 {
		t.Fatal("没查之前用安装包里带的（空）")
	}
	m.OfficialURL = g.srv.URL + "/official.json"
	if _, err := m.CheckUpdates(ctx, true); err != nil {
		t.Fatal(err)
	}
	if got := m.Official(); len(got) != 1 || got[0].Repo != "me/demo" {
		t.Errorf("官方清单：%+v", got)
	}
}

func TestUnzipRejectsBadEntries(t *testing.T) {
	for _, name := range []string{"../x", "a/../../x", "/abs", "C:/x", `a\..\x`, "a/../b/../../x"} {
		b := zipOf(t, map[string]string{"plugin.json": "{}"}, []zipEntry{{name: name, body: "x"}})
		if err := unzipTo(b, filepath.Join(t.TempDir(), "out")); err == nil {
			t.Errorf("%q 要拒", name)
		}
	}
	b := zipOf(t, map[string]string{"plugin.json": "{}", "a/b.txt": "x"}, []zipEntry{{name: "a/./c.txt", body: "y"}})
	if err := unzipTo(b, filepath.Join(t.TempDir(), "out")); err != nil {
		t.Errorf("正常的路径：%v", err)
	}
	// 按前缀核对目标路径时目标目录先 Clean：目标目录写法不规整（结尾带分隔符、带 ..）也照常解开
	root := t.TempDir()
	dest := root + string(os.PathSeparator) + "x" + string(os.PathSeparator) + ".." + string(os.PathSeparator) + "out" + string(os.PathSeparator)
	if err := unzipTo(b, dest); err != nil {
		t.Fatalf("目标目录写法不规整：%v", err)
	}
	if got, err := os.ReadFile(filepath.Join(root, "out", "a", "c.txt")); err != nil || string(got) != "y" {
		t.Errorf("解到 out/a/c.txt：%q %v", got, err)
	}
}

func TestSumFor(t *testing.T) {
	h := strings.Repeat("ab", 32)
	b := []byte("# 注释\n" + h + "  plugin.zip\n" + strings.Repeat("cd", 32) + " *plugin-linux-amd64.zip\n")
	if sumFor(b, "plugin.zip") != h || sumFor(b, "plugin-linux-amd64.zip") != strings.Repeat("cd", 32) || sumFor(b, "x.zip") != "" {
		t.Error("SHA256SUMS 格式")
	}
}

func TestNormalizeRepo(t *testing.T) {
	for in, want := range map[string]string{"me/demo": "me/demo", "https://github.com/me/demo.git": "me/demo", " github.com/me/demo/ ": "me/demo"} {
		if got, err := normalizeRepo(in); err != nil || got != want {
			t.Errorf("%q → %q %v", in, got, err)
		}
	}
	for _, bad := range []string{"", "me", "me/demo/x", "../x", "me/..", "me/de mo"} {
		if _, err := normalizeRepo(bad); err == nil {
			t.Errorf("%q 要拒", bad)
		}
	}
}
