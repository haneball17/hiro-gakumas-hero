package settings

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

type fakeUpdater struct {
	enabled   bool
	rel       *AppRelease
	err       error
	betaSeen  []bool
	installed int
	relaunch  int
	installEr error
}

func (u *fakeUpdater) Enabled() bool   { return u.enabled }
func (u *fakeUpdater) Version() string { return "0.1.1-rc.14" }
func (u *fakeUpdater) Check(_ context.Context, beta bool) (*AppRelease, error) {
	u.betaSeen = append(u.betaSeen, beta)
	return u.rel, u.err
}
func (u *fakeUpdater) Install(_ context.Context, p func(int64, int64)) error {
	u.installed++
	if p != nil {
		p(5, 10)
	}
	return u.installEr
}
func (u *fakeUpdater) Relaunch() { u.relaunch++ }

func updHost(f *fake, u *fakeUpdater, marked *int) (*plugintest.Host, *S) {
	d := f.deps()
	d.AppUpdate = u
	d.Runtime = func() RuntimeInfo { return RuntimeInfo{Source: "tag", Ref: "desktop-v0.1.1-rc.14"} }
	d.MarkRuntimeUpgrade = func() { *marked++ }
	return plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[]}`}), New(d)
}

func TestUpdateFoundInstallsMarksAndRelaunches(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true, s: Settings{Provider: "none", WizardDone: true}}
	u := &fakeUpdater{enabled: true, rel: &AppRelease{Version: "0.1.1-rc.15", Notes: "运行现状页重做"}}
	marked := 0
	h, s := updHost(f, u, &marked)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 3000)
	tt.Frame()
	if !tt.HasText("界面 0.1.1-rc.14 · 程序 0.1.1-rc.14") {
		t.Errorf("没写版本：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "检查更新"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if !tt.HasText("有新版本 0.1.1-rc.15") || !tt.HasText("运行现状页重做") {
		t.Fatalf("没显示新版：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "下载并重启"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if u.installed != 1 || marked != 1 || u.relaunch != 1 {
		t.Errorf("装 %d 次、记标记 %d 次、重启 %d 次", u.installed, marked, u.relaunch)
	}
}

func TestUpdateBlockedWhileJobRuns(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true, s: Settings{Provider: "none", WizardDone: true}}
	u := &fakeUpdater{enabled: true, rel: &AppRelease{Version: "0.1.2"}}
	marked := 0
	h, s := updHost(f, u, &marked)
	h.Live = "j1"
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 3000)
	tt.Frame()
	_ = plugintest.ClickButton(tt, "检查更新")
	tt.Frame()
	tt.Frame()
	_ = plugintest.ClickButton(tt, "下载并重启")
	tt.Frame()
	if u.installed != 0 || u.relaunch != 0 {
		t.Errorf("有任务在跑时不该更新：装 %d 次", u.installed)
	}
	if !tt.HasText("任务运行中，结束后再更新（更新会重启并停止任务）。") {
		t.Errorf("没说为什么不能更新：%q", tt.Texts())
	}
}

func TestUpdateBetaToggleAndErrors(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true, s: Settings{Provider: "none", WizardDone: true, BetaUpdates: true}}
	u := &fakeUpdater{enabled: true, err: errors.New("连不上 GitHub")}
	marked := 0
	h, s := updHost(f, u, &marked)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 3000)
	tt.Frame()
	_ = plugintest.ClickButton(tt, "检查更新")
	tt.Frame()
	tt.Frame()
	if len(u.betaSeen) != 1 || !u.betaSeen[0] {
		t.Errorf("勾了测试版就要按测试版查：%v", u.betaSeen)
	}
	if !tt.HasText("检查失败：连不上 GitHub") {
		t.Errorf("没写原因：%q", tt.Texts())
	}
	u.err = nil
	_ = plugintest.ClickButton(tt, "检查更新")
	tt.Frame()
	tt.Frame()
	if !tt.HasText("已是最新版本（01:30 查的）") {
		t.Errorf("最新版：%q", tt.Texts())
	}
}

func TestUpdateDisabledBuildSaysWhereToGetIt(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true, s: Settings{Provider: "none", WizardDone: true}}
	u := &fakeUpdater{enabled: false}
	marked := 0
	h, s := updHost(f, u, &marked)
	s.d.Runtime = func() RuntimeInfo {
		return RuntimeInfo{Source: "local", Ref: "feat_matto_x", Commit: "abcdef1234"}
	}
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 3000)
	tt.Frame()
	if !tt.HasText("界面 0.1.1-rc.14 · 程序 本机代码（feat_matto_x · abcdef1）") {
		t.Errorf("本机代码要写分支和提交：%q", tt.Texts())
	}
	if tt.HasText("检查更新") {
		t.Error("不能自己更新的包不该有「检查更新」")
	}
}

// 打开后过一会儿自动查一次；查到了侧栏底部出「有新版本 x（点击更新）」
func TestFooterAutoChecksOnce(t *testing.T) {
	old := UpdateCheckDelay
	UpdateCheckDelay = 0
	defer func() { UpdateCheckDelay = old }()
	f := &fake{secrets: map[string]string{}, ready: true, s: Settings{Provider: "none", WizardDone: true}}
	u := &fakeUpdater{enabled: true, rel: &AppRelease{Version: "0.1.2"}}
	marked := 0
	h, s := updHost(f, u, &marked)
	p := s.Plugin()
	tt := ui.NewTester(func(c *ui.Context) { p.Footer(c, h) }, 300, 400)
	for i := 0; i < 4; i++ {
		tt.Frame()
		h.At = h.At.Add(time.Second)
	}
	if len(u.betaSeen) != 1 {
		t.Errorf("只该查一次：%d", len(u.betaSeen))
	}
	if !tt.HasText("有新版本 0.1.2（点击更新）") {
		t.Fatalf("侧栏没提示：%q", tt.Texts())
	}
	if err := tt.Click("有新版本 0.1.2（点击更新）"); err != nil {
		t.Fatal(err)
	}
	if h.Panel != [2]string{"settings", ""} {
		t.Errorf("没打开设置：%v", h.Panel)
	}
}

// 界面刚自己更新过：重启后运行环境和界面不一致，就自动接着更新运行环境（只一次）
func TestResumesRuntimeUpgradeAfterRelaunch(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true, s: Settings{Provider: "none", WizardDone: true}}
	d := f.deps()
	d.BootStatus = func(context.Context) BootStatus {
		return BootStatus{Ready: true, Behind: "程序是 0.1.1-rc.14，界面是 0.1.1-rc.15"}
	}
	upgrades := 0
	d.BootUpgrade = func(context.Context, func(string)) error { upgrades++; return nil }
	flag := true
	d.TakeRuntimeUpgrade = func() bool { was := flag; flag = false; return was }
	s := New(d)
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s.Recheck(h)
	s.Recheck(h)
	if upgrades != 1 {
		t.Errorf("应自动更新运行环境一次：%d", upgrades)
	}
}

// 本机换进去的代码（source=local）：界面自己更新后，即使没写「不一致」也要换回发布版程序
func TestResumesRuntimeUpgradeFromLocalCode(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true, s: Settings{Provider: "none", WizardDone: true}}
	d := f.deps()
	d.BootStatus = func(context.Context) BootStatus { return BootStatus{Ready: true} }
	upgrades := 0
	d.BootUpgrade = func(context.Context, func(string)) error { upgrades++; return nil }
	d.Runtime = func() RuntimeInfo { return RuntimeInfo{Source: "local", Ref: "feat_x"} }
	flag := true
	d.TakeRuntimeUpgrade = func() bool { was := flag; flag = false; return was }
	s := New(d)
	s.Recheck(plugintest.New(nil))
	if upgrades != 1 {
		t.Errorf("本机代码在界面更新后要换回发布版：%d", upgrades)
	}
	// 没有更新标记时不动本机代码
	flag, upgrades = false, 0
	s.Recheck(plugintest.New(nil))
	if upgrades != 0 {
		t.Errorf("没自更新过不该换掉本机代码：%d", upgrades)
	}
}
