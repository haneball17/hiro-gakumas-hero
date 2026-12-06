package extplugin

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 管理插件页的离屏测试：官方 / 已安装两组、新版本提示、权限变化、打局时禁用、版本不够、固定、卸载问数据。

func panelTester(m *Manager, h *plugintest.Host) *ui.Tester {
	return ui.NewTester(plugintest.PanelView(func(c *ui.Context) { m.Panel(c, h) }), 560, 1600)
}

func click(t *testing.T, tt *ui.Tester, name string) {
	t.Helper()
	tt.Frame()
	if err := plugintest.ClickButton(tt, name); err != nil {
		t.Fatalf("%v；屏上：%q", err, tt.Texts())
	}
	tt.Frame()
	tt.Frame()
}

func mustText(t *testing.T, tt *ui.Tester, texts ...string) {
	t.Helper()
	tt.Frame()
	for _, s := range texts {
		if !tt.HasText(s) {
			t.Fatalf("屏上没有 %q：%q", s, tt.Texts())
		}
	}
}

func noText(t *testing.T, tt *ui.Tester, texts ...string) {
	t.Helper()
	tt.Frame()
	for _, s := range texts {
		if tt.HasText(s) {
			t.Fatalf("屏上不该有 %q：%q", s, tt.Texts())
		}
	}
}

func disabled(t *testing.T, tt *ui.Tester, name string) bool {
	t.Helper()
	tt.Frame()
	a, ok := tt.AccessByRole(ui.RoleButton, name)
	if !ok {
		t.Fatalf("没有按钮 %q：%q", name, tt.Texts())
	}
	return a.Disabled
}

func TestPanelEmptyHidesOfficialGroup(t *testing.T) {
	m := ghManager(t)
	tt := panelTester(m, plugintest.New(nil))
	mustText(t, tt, "外部插件", "尚未安装外部插件。", "从 GitHub 安装", "从文件夹安装", "还没检查过更新（每天自动查一次，只查从 GitHub 装的）")
	noText(t, tt, "官方", "已安装")
}

func TestPanelOfficialGroup(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	m.official = []Official{{ID: "demo", Name: "示例插件", Repo: "me/demo", Description: "官方的示例", Maintainer: "matto"}}
	h := plugintest.New(nil)
	tt := panelTester(m, h)
	mustText(t, tt, "官方", "已安装", "官方的示例", "me/demo", "尚未安装外部插件。")
	click(t, tt, "安装")
	mustText(t, tt, "已安装 0.1.0", "已安装「示例插件」0.1.0，请确认权限后启用。", "GitHub me/demo", "未授权", "好了") // 做完标「好了」（#275 复核）
}

// 端到端（离屏界面 + 假 GitHub）：从 GitHub 装 v0.1.0 → 查到更新 → 更新到 v0.2.0（权限变多，停在「权限已变更」）
// → 重新同意 → 退回 v0.1.0（记成跳过，不再提示）。
func TestPanelEndToEndInstallUpdateRollback(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	h := plugintest.New(nil)
	h.HomeDir = m.Home
	tt := panelTester(m, h)

	m.repo = "me/demo"
	click(t, tt, "安装")
	mustText(t, tt, "已安装「示例插件」0.1.0，请确认权限后启用。", "demo 0.1.0", "GitHub me/demo", "未授权")
	if m.repo != "" {
		t.Error("装好以后清掉填的仓库名")
	}
	click(t, tt, "同意并启用")
	mustText(t, tt, "已启用")
	dir := filepath.Join(m.Home, "plugins", "demo")
	_ = os.WriteFile(filepath.Join(dir, "settings.json"), []byte("设置"), 0o600)

	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0", "run start daily", "run start hajime")))
	click(t, tt, "检查更新")
	mustText(t, tt, "有 1 个插件可以更新。", "有新版本 0.2.0", "## v0.2.0\n- 改了一些东西", "新增游戏操作：run start hajime",
		"要的权限有变化，更新后先不启用，等你重新同意。", "上次检查：")

	// 打局时不能更新
	h.Live = "j1"
	if !disabled(t, tt, "更新到 0.2.0") {
		t.Fatal("有局在跑时「更新」要禁用")
	}
	mustText(t, tt, "正在打局，打完再安装、更新、退回或卸载插件。")
	h.Live = ""

	click(t, tt, "更新到 0.2.0")
	mustText(t, tt, "已更新到 0.2.0。要的权限有变化，确认后再启用。", "demo 0.2.0", "权限已变更", "退回 0.1.0")
	noText(t, tt, "有新版本 0.2.0")
	if m.Reg.ByID("demo") != nil {
		t.Fatal("权限变多，没重新同意前不该启用")
	}
	click(t, tt, "同意并启用")
	mustText(t, tt, "已启用")
	if m.Reg.ByID("demo") == nil {
		t.Fatal("重新同意后要启用")
	}
	if b, _ := os.ReadFile(filepath.Join(dir, "settings.json")); string(b) != "设置" {
		t.Error("插件自己的设置更新后还在")
	}

	h.Live = "j1"
	if !disabled(t, tt, "退回 0.1.0") {
		t.Fatal("有局在跑时「退回」要禁用")
	}
	h.Live = ""
	click(t, tt, "退回 0.1.0")
	mustText(t, tt, "已退回「示例插件」0.1.0，之后不再提示 0.2.0。", "demo 0.1.0", "已启用")
	noText(t, tt, "退回 0.1.0")
	click(t, tt, "检查更新")
	mustText(t, tt, "从 GitHub 装的插件都是最新版。")
	noText(t, tt, "有新版本 0.2.0")
	if b, _ := os.ReadFile(filepath.Join(dir, "settings.json")); string(b) != "设置" {
		t.Error("插件自己的设置退回后还在")
	}
}

func TestPanelBlockedUpdateAndPin(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	next := demoManifest("0.2.0")
	next["requires"] = map[string]any{"hiro": ">=0.3.0"}
	g.add("me/demo", rel("v0.2.0", next))
	if _, err := m.CheckUpdates(ctx, true); err != nil {
		t.Fatal(err)
	}
	h := plugintest.New(nil)
	tt := panelTester(m, h)
	mustText(t, tt, "有新版本 0.2.0", "需要初星助手 ≥ 0.3.0，现在是 0.2.0，先更新初星助手再更新这个插件。")
	if _, ok := tt.AccessByRole(ui.RoleButton, "更新到 0.2.0"); ok {
		t.Error("版本不够时不给「更新」")
	}
	click(t, tt, "固定在当前版本")
	mustText(t, tt, "已固定在 0.1.0，不提示更新", "取消固定")
	noText(t, tt, "有新版本 0.2.0")
	click(t, tt, "取消固定")
	noText(t, tt, "已固定在 0.1.0，不提示更新")
	// 换渠道
	click(t, tt, "接收预发布版本")
	mustText(t, tt, "GitHub me/demo · 接收预发布版本", "只接收正式版")
}

func TestPanelSkipVersion(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	_, _ = m.CheckUpdates(ctx, true)
	tt := panelTester(m, plugintest.New(nil))
	mustText(t, tt, "有新版本 0.2.0")
	noText(t, tt, "要的权限有变化，更新后先不启用，等你重新同意。", "新增游戏操作：")
	click(t, tt, "跳过这个版本")
	noText(t, tt, "有新版本 0.2.0")
	if src, _ := m.Source("demo"); src.Skip != "0.2.0" {
		t.Errorf("跳过：%+v", src)
	}
}

func TestPanelBlockedPluginNotEnabled(t *testing.T) {
	t.Setenv("EXTPLUGIN_FAKE", "1")
	dir := t.TempDir()
	man := demoManifest("0.1.0")
	man["requires"] = map[string]any{"hiro": ">=0.3.0"}
	writeManifest(t, dir, man)
	m := ghManager(t)
	m.AppVersion = ""
	if _, err := m.Install(dir); err != nil {
		t.Fatal(err)
	}
	m.AppVersion = "0.2.0"
	m.Load()
	tt := panelTester(m, plugintest.New(nil))
	mustText(t, tt, "版本不够 · 未启用", "需要初星助手 ≥ 0.3.0，现在是 0.2.0，所以没有启用。", "本机文件夹")
	if _, ok := tt.AccessByRole(ui.RoleButton, "同意并启用"); ok {
		t.Error("版本不够时不给「同意并启用」")
	}
}

func TestPanelUninstallAsksAboutData(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("demo"); err != nil {
		t.Fatal(err)
	}
	data := filepath.Join(m.Home, "plugin-data", "demo")
	_ = os.WriteFile(filepath.Join(data, "x.txt"), []byte("x"), 0o600)
	tt := panelTester(m, plugintest.New(nil))
	click(t, tt, "卸载")
	mustText(t, tt, "「示例插件」在 plugin-data/demo 里存了自己的数据。要一起删掉吗？")
	click(t, tt, "取消")
	noText(t, tt, "卸载并删除数据")
	click(t, tt, "卸载")
	click(t, tt, "卸载并删除数据")
	mustText(t, tt, "尚未安装外部插件。")
	if _, err := os.Stat(data); !os.IsNotExist(err) {
		t.Error("数据要删掉")
	}
}

func TestPanelGitHubInstallErrorKeepsInput(t *testing.T) {
	newFakeGH(t)
	m := ghManager(t)
	tt := panelTester(m, plugintest.New(nil))
	m.repo = "me/nothing"
	click(t, tt, "安装")
	tt.Frame()
	found := false
	for _, s := range tt.Texts() {
		if strings.Contains(s, "找不到") {
			found = true
		}
	}
	if !found || m.repo != "me/nothing" {
		t.Errorf("失败时写原因、留着仓库名：%q %q", tt.Texts(), m.repo)
	}
}

// 11-30 critique：「插件以你的权限运行」是页首的警示提示块；装 / 更新的结果画在页首（原来在整页最底），出错标「没做成」、能关掉。
func TestPanelTrustAndResultOnTop(t *testing.T) {
	m := &Manager{Home: t.TempDir(), Reg: (&pluginRegistry{}).r()}
	h := plugintest.New(nil)
	tt := panelTester(m, h)
	mustText(t, tt, "只装信得过的插件", "能读写你的文件", "经初星助手发起的游戏操作", "插件绕开助手自己做的事，助手管不住")
	m.src = filepath.Join(t.TempDir(), "没有这个目录")
	tt.Frame()
	var local ui.AccessInfo // 页面上两个「安装」：点「从文件夹安装」那个（在下面）
	for _, x := range tt.AccessAll() {
		if x.Role == ui.RoleButton && x.Name == "安装" && x.Bounds.Y > local.Bounds.Y {
			local = x
		}
	}
	tt.ClickAt(local.Bounds.X+local.Bounds.W/2, local.Bounds.Y+local.Bounds.H/2)
	tt.Frame()
	tt.Frame()
	mustText(t, tt, "没做成")
	note, ok1 := tt.Find("没做成")
	gh, ok2 := tt.Find("从文件夹安装")
	if !ok1 || !ok2 || note.Y > gh.Y {
		t.Errorf("结果要在页首（在「从文件夹安装」上面）：%v %v", note, gh)
	}
	mustText(t, tt, "插件：没做成") // 按钮可能在页面下面：同时弹提示条（改后 critique P1）
	click(t, tt, "知道了")
	for _, x := range tt.Texts() {
		if x == "没做成" {
			t.Errorf("点「知道了」后页首的块要关掉：%q", tt.Texts())
		}
	}
	tt.Advance(10 * time.Second) // 提示条到时消失
	tt.Frame()
	noText(t, tt, "插件：没做成")
	// 再装一次、同样的错：照样弹（去重按每次结果，不按文字，#275 CodeRabbit）
	tt.ClickAt(local.Bounds.X+local.Bounds.W/2, local.Bounds.Y+local.Bounds.H/2)
	tt.Frame()
	tt.Frame()
	mustText(t, tt, "插件：没做成")
}
