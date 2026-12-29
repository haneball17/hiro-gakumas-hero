package settings

import (
	"context"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func TestDmmLocaleStageLabelsAndFailClosed(t *testing.T) {
	cases := []struct {
		st   *DmmComponentStatus
		want string
	}{
		{nil, "画面未核对"},
		{&DmmComponentStatus{Stage: "not_installed"}, "未安装"},
		{&DmmComponentStatus{Stage: "plugin_not_active"}, "插件未激活"},
		{&DmmComponentStatus{Stage: "resources_not_ready"}, "翻译资源未就绪"},
		{&DmmComponentStatus{Stage: "screen_unverified"}, "画面未核对"},
		{&DmmComponentStatus{Stage: "ready"}, "可以运行"},
		{&DmmComponentStatus{Stage: "manual_required"}, "需要人工接管"},
		{&DmmComponentStatus{Stage: "future_unknown_stage"}, "需要人工接管"},
		{&DmmComponentStatus{Status: "unknown_phase"}, "需要人工接管"},
		// Legacy responses omitting Stage under zh-CN MUST NOT report "可以运行"
		{&DmmComponentStatus{Status: "committed", Locale: "zh-CN"}, "画面未核对"},
		{&DmmComponentStatus{Status: "rolled_back", Locale: "zh-CN"}, "画面未核对"},
		{&DmmComponentStatus{Status: "committed", Locale: "ja"}, "可以运行"},
	}
	for _, tc := range cases {
		if got := DmmStageLabel(tc.st); got != tc.want {
			t.Errorf("DmmStageLabel(%+v) = %q, want %q", tc.st, got, tc.want)
		}
	}
}

func TestDmmLocaleSelectorDoesNotUninstallPluginsWhenDisabled(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{WizardDone: true, DmmGameDir: `E:\game\gakumas`, DmmLocale: "ja"}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[]}`})
	d := f.deps()
	var compCalls []string
	d.DmmComponent = func(_ context.Context, action, _ string, _ bool) (DmmComponentStatus, error) {
		compCalls = append(compCalls, action)
		return DmmComponentStatus{OK: true, Action: action, Status: "committed", Stage: "ready", StageLabel: "可以运行"}, nil
	}
	s := New(d)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "game") }), 620, 1200)

	if !tt.HasText("日文原版") || !tt.HasText("简体中文（GakuLocalify）") {
		t.Fatalf("设置页应显示两种语言选项：%q", tt.Texts())
	}

	// Switch to zh-CN
	if err := tt.Click("简体中文（GakuLocalify）"); err != nil {
		t.Fatalf("切换简体中文失败：%v %q", err, tt.Texts())
	}
	tt.Frame()
	if f.s.DmmLocale != "zh-CN" {
		t.Fatalf("应保存 zh-CN，got=%q", f.s.DmmLocale)
	}
	if !tt.HasText("中文兼容性状态：画面未核对") {
		t.Fatalf("切到 zh-CN 后应展示阶段状态：%q", tt.Texts())
	}

	// Switch back to ja -> MUST NOT invoke DmmComponent (never uninstalls player localization plugins)
	if err := tt.Click("日文原版"); err != nil {
		t.Fatalf("切回日文原版失败：%v %q", err, tt.Texts())
	}
	tt.Frame()
	if f.s.DmmLocale != "ja" {
		t.Fatalf("应保存 ja，got=%q", f.s.DmmLocale)
	}
	if len(compCalls) != 0 {
		t.Fatalf("关闭中文开关绝不应调用组件卸载/回滚，got calls=%v", compCalls)
	}
}

func TestNormalizeDmmLocaleRejectsInvalidValues(t *testing.T) {
	if got, err := NormalizeDmmLocale(""); err != nil || got != "ja" {
		t.Fatalf("empty -> ja failed: %q %v", got, err)
	}
	if got, err := NormalizeDmmLocale("ja"); err != nil || got != "ja" {
		t.Fatalf("ja failed: %q %v", got, err)
	}
	if got, err := NormalizeDmmLocale("zh-CN"); err != nil || got != "zh-CN" {
		t.Fatalf("zh-CN failed: %q %v", got, err)
	}
	if _, err := NormalizeDmmLocale("zh-TW"); err == nil {
		t.Fatal("zh-TW should be rejected")
	}
}

func TestDmmLocaleInvalidSettingShowsErrorNotJa(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{WizardDone: true, DmmGameDir: `E:\game\gakumas`, DmmLocale: "zh-TW"}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	d.DmmComponent = func(_ context.Context, _, _ string, _ bool) (DmmComponentStatus, error) {
		return DmmComponentStatus{OK: true}, nil
	}
	s := New(d)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "game") }), 620, 1200)
	if !tt.HasText("DMM 语言配置无效") || !tt.HasText("需要人工接管") {
		t.Fatalf("非法 dmm_locale 必须显式报错且不能静默显示为日文原版：%q", tt.Texts())
	}
}
