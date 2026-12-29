package settings

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

type fake struct {
	s       Settings
	saved   []string // 存过的 Key（只记有没有，不记值）
	secrets map[string]string
	ready   bool
}

func (f *fake) deps() Deps {
	return Deps{
		Settings:  func() Settings { return f.s },
		Save:      func(s Settings, key string) error { f.s = s; f.saved = append(f.saved, key); return nil },
		Providers: func() []Preset { return []Preset{{ID: "deepseek", DefaultModel: "deepseek-chat"}, {ID: "custom"}} },
		Models:    func(context.Context, string, string, string) ([]string, error) { return []string{"deepseek-chat"}, nil },
		Test:      func(context.Context) (bool, string) { return true, "模型回答：好" },
		BootStatus: func(context.Context) BootStatus {
			return BootStatus{Ready: f.ready, Steps: []string{"下载 uv", "装 Python 环境"}}
		},
		BootRun:   func(context.Context, func(string)) error { f.ready = true; return nil },
		BootReset: func() error { return nil },
		SetSecret: func(_ context.Context, name, value string) hiroapi.Result {
			f.secrets[name] = value
			return hiroapi.Result{OK: true}
		},
	}
}

func TestGateShowsFirstRunUntilDone(t *testing.T) {
	f := &fake{secrets: map[string]string{}}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s := New(f.deps())
	tt := ui.NewTester(func(c *ui.Context) {
		if !s.Gate(c, h) {
			ui.Text(c, "主界面")
		}
	}, 1280, 800)
	if !tt.HasText("初始配置") || tt.HasText("主界面") {
		t.Fatalf("环境没装好时应先走初始配置：%q", tt.Texts())
	}
	f.ready, f.s.WizardDone = true, true
	s.Recheck(h)
	tt.Frame()
	if !tt.HasText("主界面") {
		t.Errorf("装好、走完之后进主界面：%q", tt.Texts())
	}
}

func TestSaveKeyGoesToStoreNotChat(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	h := plugintest.New(nil)
	s := New(f.deps())
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "model") }), 560, 1200)
	s.key = "sk-test-not-real"
	if err := plugintest.ClickButton(tt, "保存模型设置"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	if len(f.saved) != 1 || f.saved[0] != "sk-test-not-real" {
		t.Errorf("Key 没交给存储：%d 次", len(f.saved))
	}
	if s.key != "" {
		t.Error("保存后输入框要清空")
	}
	if len(h.Posted) != 0 || len(h.Asked) != 0 {
		t.Error("Key 不能进对话")
	}
	for _, txt := range tt.Texts() {
		if strings.Contains(txt, "sk-test-not-real") {
			t.Error("界面上出现了 Key 明文")
		}
	}
}

func TestDeviceStatusFooterAndContext(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", Model: "deepseek-chat", HasKey: true, WizardDone: true}
	h := plugintest.New(map[string]string{"doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`})
	s := New(f.deps())
	p := s.Plugin()
	s.Probe(h)
	tt := ui.NewTester(func(c *ui.Context) { ui.Column(c).Children(func() { p.Footer(c, h) }) }, 232, 80)
	if !tt.HasText("学マス（PlayCover） 已连接") || !tt.HasText("DeepSeek · deepseek-chat") {
		t.Errorf("侧栏底部：%q", tt.Texts())
	}
	out := p.Context(context.Background(), h)
	if !strings.Contains(out, "已连接") || !strings.Contains(out, "01:30 试连") {
		t.Errorf("上下文：%q", out)
	}
	if h.Called("doctor --probe") && strings.Count(strings.Join(flat(h.Calls), "|"), "doctor --probe") > 1 {
		t.Error("算上下文时不该再试连")
	}
}

func flat(cs [][]string) []string {
	var out []string
	for _, c := range cs {
		out = append(out, strings.Join(c, " "))
	}
	return out
}

// M5：环境状态还没回来时不画「第一次使用」（免得每次启动闪一下）。
func TestGateDoesNotFlashWizardWhileChecking(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s.WizardDone = true
	h := plugintest.New(nil)
	s := New(f.deps())
	var queued []func() func()
	hh := &deferHost{Host: h, q: &queued}
	tt := ui.NewTester(func(c *ui.Context) {
		if !s.Gate(c, hh) {
			ui.Text(c, "主界面")
		}
	}, 800, 600)
	if tt.HasText("初始配置") {
		t.Error("还在检查时不该画初始配置")
	}
	for _, w := range queued {
		if a := w(); a != nil {
			a()
		}
	}
	tt.Frame()
	if !tt.HasText("主界面") {
		t.Errorf("检查完进主界面：%q", tt.Texts())
	}
}

type deferHost struct {
	*plugintest.Host
	q *[]func() func()
}

func (d *deferHost) Go(work func() func()) { *d.q = append(*d.q, work) }

// 11-25 review：操作权限挪进对话框左下角（11-26 页面模式在侧栏底部），设置页只写现在是哪一档、去哪换。
func TestPermissionPointsToComposer(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 2400)
	tt.Frame()
	if !tt.HasText("当前档位：「低风险自动」。可在侧栏底部或 AI 助手输入框左下角随时切换。") || tt.HasText("每次确认") {
		t.Errorf("设置页应只写档位和去哪换：%q", tt.Texts())
	}
}

// G1 实测（11-26）：首次打开到开局 14 下，超过目标 12 下（N5）。
// 进「连游戏」这一步就自己试连一次；模型这一步填好 Key 直接点「下一步」：先存、再测，测通了自己进下一步。
func wizardAt(t *testing.T, f *fake, h *plugintest.Host, step int) (*S, *ui.Tester) {
	t.Helper()
	s := New(f.deps())
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step = step
	tt.Frame()
	tt.Frame()
	return s, tt
}

func TestWizardConnectStepProbesByItself(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`})
	s, tt := wizardAt(t, f, h, 1)
	tt.Frame()
	// 进这一步自己试连，但有设备选择后不自动跳走，停在「连接游戏」供确认或切换设备
	if !h.Called("doctor --probe") || s.step != 1 || !strings.Contains(s.deviceContext(), "已连接") || !tt.HasText("下一步") {
		t.Errorf("进连游戏这一步应自己试连并留在当前页供选设备：step=%d %v %q", s.step, h.Calls, tt.Texts())
	}
}

func TestWizardModelNextSavesTestsAndAdvances(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s, tt := wizardAt(t, f, h, 3)
	s.key = "sk-test-not-real"
	tt.Frame()
	if err := plugintest.ClickButton(tt, "下一步"); err != nil {
		t.Fatalf("填了 Key 下一步应能点：%v %q", err, tt.Texts())
	}
	tt.Frame()
	tt.Frame()
	var keys []string // 只看存了 Key 的那几次（向导每进一步还会存一次步数，key 为空）
	for _, k := range f.saved {
		if k != "" {
			keys = append(keys, k)
		}
	}
	if len(keys) != 1 || keys[0] != "sk-test-not-real" {
		t.Errorf("下一步要先存 Key：%v", keys)
	}
	if s.step != 4 {
		t.Errorf("测通了应自己进下一步，现在第 %d 步", s.step)
	}
}

// N92（G3r3）：向导模型这一步「下一步」本来就先存再测，页面上还摆着「测试连接」，小白先点它再点「下一步」，多一下；
// 测完多出的「模型回答」一行还把「下一步」挤下去（g3r8 点空一次）。向导里不放「测试连接」，设置页照旧有。
func TestWizardModelStepHasNoSeparateTestButton(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", Model: "deepseek-chat", HasKey: true}, secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	_, tt := wizardAt(t, f, h, 3)
	if tt.HasText("测试连接") || !tt.HasText("下一步") {
		t.Errorf("向导模型这一步不该有单独的「测试连接」：%q", tt.Texts())
	}
	if !tt.HasText("点「下一步」会先测") {
		t.Errorf("要告诉玩家「下一步」会先测：%q", tt.Texts())
	}
}

// #649 审查：向导里不放「测试连接」后，Codex / Claude CLI（不要 Key）原来点「下一步」只存不测，就没处测命令行能不能用了。
// 现在这两种「下一步」也先测：测通进下一步，测不通留在这一步写原因；「不使用模型」没什么可测，照旧直接走。
func TestWizardCLIProviderNextTests(t *testing.T) {
	for _, prov := range []string{"codex", "claude"} {
		f := &fake{secrets: map[string]string{}, ready: true}
		h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
		d := f.deps()
		tests, ok := 0, false
		d.Test = func(context.Context) (bool, string) {
			tests++
			if ok {
				return true, "模型回答：好"
			}
			return false, "没找到 " + prov + " 命令"
		}
		s := New(d)
		tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
		tt.Frame()
		s.step = 3
		tt.Frame() // 进这一步时表单按已存的设置填一次，之后再选服务商
		s.provider = prov
		tt.Frame()
		if !tt.HasText("点「下一步」会先测") {
			t.Errorf("%s：要告诉玩家「下一步」会先测：%q", prov, tt.Texts())
		}
		_ = plugintest.ClickButton(tt, "下一步")
		tt.Frame()
		tt.Frame()
		if tests != 1 || s.step != 3 || !tt.HasText("没找到 "+prov+" 命令") {
			t.Errorf("%s：测不通要留在这一步写原因：测了 %d 次 第 %d 步 %q", prov, tests, s.step, tt.Texts())
		}
		ok = true
		_ = plugintest.ClickButton(tt, "下一步")
		tt.Frame()
		tt.Frame()
		if tests != 2 || s.step != 4 {
			t.Errorf("%s：测通了应进下一步：测了 %d 次 第 %d 步", prov, tests, s.step)
		}
	}
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	tested := false
	d.Test = func(context.Context) (bool, string) { tested = true; return true, "" }
	s := New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step = 3
	tt.Frame() // 进这一步时表单按已存的设置填一次，之后再选服务商
	s.provider = "none"
	tt.Frame()
	_ = plugintest.ClickButton(tt, "下一步")
	tt.Frame()
	if tested || s.step != 4 || tt.HasText("点「下一步」会先测") {
		t.Errorf("不使用模型：不测、直接下一步：tested=%v 第 %d 步", tested, s.step)
	}
}

func TestWizardModelNextStaysWhenTestFails(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	d.Test = func(context.Context) (bool, string) { return false, "Key 不对（401）" }
	s := New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step, s.key = 3, "sk-bad"
	tt.Frame()
	_ = plugintest.ClickButton(tt, "下一步")
	tt.Frame()
	tt.Frame()
	if s.step != 3 || !tt.HasText("Key 不对（401）") {
		t.Errorf("测不通要留在这一步并说原因：第 %d 步 %q", s.step, tt.Texts())
	}
}

// CodeRabbit #105：切到另一家已经存过 Key 的服务商，不填新 Key 也能直接「下一步」
func TestWizardModelNextWithStoredKeyOfOtherProvider(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "custom", HasKey: true, HasKeys: map[string]bool{"deepseek": true, "custom": true}}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s, tt := wizardAt(t, f, h, 3)
	s.provider = "deepseek"
	tt.Frame()
	if err := plugintest.ClickButton(tt, "下一步"); err != nil {
		t.Fatalf("这家存过 Key，下一步应能点：%v", err)
	}
	tt.Frame()
	tt.Frame()
	if s.step != 4 {
		t.Errorf("应测通后进下一步，现在第 %d 步", s.step)
	}
}

// CodeRabbit #105：测试期间改了表单，旧配置测通也不自动往下走
func TestWizardModelNoAdvanceIfFormChangedDuringTest(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	var s *S
	d.Test = func(context.Context) (bool, string) {
		s.model = "another-model" // 测试还没回来，玩家就改了模型
		return true, "模型回答：好"
	}
	s = New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step, s.key = 3, "sk-test-not-real"
	tt.Frame()
	_ = plugintest.ClickButton(tt, "下一步")
	tt.Frame()
	tt.Frame()
	if s.step != 3 {
		t.Errorf("表单改过就不该自动前进，现在第 %d 步", s.step)
	}
}

// CodeRabbit #105：测试期间又粘了新 Key，旧 Key 测通也不自动往下走
func TestWizardModelNoAdvanceIfKeyTypedDuringTest(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	var s *S
	d.Test = func(context.Context) (bool, string) {
		s.key = "sk-another" // 测试还没回来，玩家又粘了一个 Key
		return true, "模型回答：好"
	}
	s = New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step, s.key = 3, "sk-test-not-real"
	tt.Frame()
	_ = plugintest.ClickButton(tt, "下一步")
	tt.Frame()
	if s.step != 3 {
		t.Errorf("测试期间粘了新 Key 就不该自动前进，现在第 %d 步", s.step)
	}
}

// 运行环境那块写现在用的文字识别后端（doctor 的 ocr 项）；SIMD 没装好时用红字说明并给出再装一次的办法。
func TestPanelShowsTheOcrBackendFromDoctor(t *testing.T) {
	cases := []struct {
		name, item string
		want       []string
	}{
		{"SIMD", `{"id":"ocr","ok":true,"detail":"SIMD PaddleOCR（PP-OCRv6，有显卡走 Vulkan）"}`, []string{"文字识别：SIMD PaddleOCR"}},
		{"fallback", `{"id":"ocr","ok":false,"detail":"RapidOCR（SIMD 没装好：找不到 .NET 10 Runtime）","next":"设置 → 运行环境 →「重装运行环境」会再试一次装 SIMD"}`,
			[]string{"文字识别：RapidOCR（SIMD 没装好", "重装运行环境"}},
	}
	for _, tc := range cases {
		f := &fake{secrets: map[string]string{}, ready: true}
		f.s = Settings{Provider: "deepseek", WizardDone: true}
		h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[` + tc.item + `]}`})
		s := New(f.deps())
		p := s.Plugin()
		tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 2400) // 「培育」一节加进来后页面更长：「重装运行环境」在 1600 底边上点不全
		tt.Frame()
		s.Probe(h)
		tt.Frame()
		tt.Frame()
		for _, w := range tc.want {
			if !tt.HasText(w) {
				t.Errorf("%s：缺 %q：%q", tc.name, w, tt.Texts())
			}
		}
	}
}

func TestPanelHasNoOcrLineBeforeDoctorHasRun(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s := New(f.deps())
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 2400) // 「培育」一节加进来后页面更长：「重装运行环境」在 1600 底边上点不全
	tt.Frame()
	tt.Frame()
	if tt.HasText("文字识别：") {
		t.Errorf("还没读到 doctor 时不该画：%q", tt.Texts())
	}
}

// CodeRabbit #115：重装运行环境（装好 SIMD）之后，「文字识别」那一行要跟着刷新，不能一直显示旧的「没装好」；
// 游戏已经试连过（deviceOK 有值）时也要刷，而且不为此重新连游戏。
func TestReinstallRefreshesTheOcrLine(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	stale := `{"id":"ocr","ok":false,"detail":"RapidOCR（SIMD 没装好：找不到 .NET 10 Runtime）","next":"设置 → 运行环境 →「重装运行环境」会再试一次装 SIMD"}`
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[` + stale + `]}`})
	d := f.deps()
	d.BootReset = func() error { return nil }
	d.BootRun = func(context.Context, func(string)) error {
		h.Resp["doctor"] = hiroapi.Result{OK: true, Data: []byte(`{"items":[{"id":"platform","ok":null,"detail":"还没试连游戏"},{"id":"ocr","ok":true,"detail":"SIMD PaddleOCR（PP-OCRv6，有显卡走 Vulkan）"}]}`)}
		return nil
	}
	s := New(d)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 2400) // 「培育」一节加进来后页面更长：「重装运行环境」在 1600 底边上点不全
	tt.Frame()
	s.Probe(h)
	tt.Frame()
	tt.Frame()
	if !tt.HasText("文字识别：RapidOCR（SIMD 没装好") {
		t.Fatalf("前提：先显示没装好：%q", tt.Texts())
	}
	probes := strings.Count(strings.Join(flat(h.Calls), "|"), "doctor --probe")
	if err := plugintest.ClickButton(tt, "重装运行环境"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, "确认重装"); err != nil { // 用户 11-30 定：重装要先确认
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	tt.Frame()
	tt.Frame()
	if !tt.HasText("文字识别：SIMD PaddleOCR") || tt.HasText("SIMD 没装好") {
		t.Errorf("装好后应显示 SIMD：%q", tt.Texts())
	}
	if n := strings.Count(strings.Join(flat(h.Calls), "|"), "doctor --probe"); n != probes {
		t.Errorf("刷新文字识别不该重新连游戏：试连 %d → %d 次", probes, n)
	}
}

// 设计 5.6 / D4：「开局前自动补扫回忆」开关在设置里，缺省关，勾上存进 settings.json 的 scan_before_start
func TestScanBeforeStartToggle(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 2600)
	tt.Frame()
	if f.s.ScanBeforeStart {
		t.Fatal("缺省应关")
	}
	if err := tt.Click(scanBeforeStartLabel); err != nil {
		t.Fatalf("设置里没有开局前补扫开关：%v %q", err, tt.Texts())
	}
	tt.Frame()
	if !f.s.ScanBeforeStart {
		t.Fatalf("勾上后应保存：%+v", f.s)
	}
}

// 「卡片显示」缺省列表，点「网格」存 library_grid
func TestCardViewSetting(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 1200)
	tt.Frame()
	if !tt.HasText("卡片显示") || f.s.LibraryGrid {
		t.Fatalf("界面一节应有卡片显示、缺省列表：%+v %q", f.s, tt.Texts())
	}
	if err := tt.Click("网格"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !f.s.LibraryGrid {
		t.Fatalf("点网格后应保存：%+v", f.s)
	}
	if err := tt.Click("列表"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.s.LibraryGrid {
		t.Fatalf("点回列表后应关：%+v", f.s)
	}
}

// D10（用户 11-26 18:14 定）：「回忆按片扫描」缺省开，取消勾选存 memory_slices_off
func TestMemorySlicesToggle(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 2800)
	tt.Frame()
	if f.s.MemorySlicesOff {
		t.Fatal("缺省应开")
	}
	if err := tt.Click(memorySlicesLabel); err != nil {
		t.Fatalf("设置里没有按片扫描开关：%v", err)
	}
	tt.Frame()
	if !f.s.MemorySlicesOff {
		t.Fatalf("取消勾选后应记成关：%+v", f.s)
	}
}

// G3（11-26 Windows 小白验收）：DMM 游戏是管理员运行、初星助手不是时，连游戏这一步给「以管理员身份重新打开」，点了就调 RelaunchAdmin；
// 「是否允许」点了「否」时把原因显示出来。没有 need_admin 或这个系统不需要（RelaunchAdmin 为 nil）时没有这个按钮。
func TestWizardConnectOffersRelaunchAsAdmin(t *testing.T) {
	item := `{"id":"platform","ok":false,"detail":"Windows · DMM 版：游戏是以管理员身份运行的，初星助手现在不是管理员，截不到游戏画面","next":"点「以管理员身份重新打开」","need_admin":true}`
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[` + item + `]}`})
	calls := 0
	d := f.deps()
	d.RelaunchAdmin = func() error {
		calls++
		return errors.New("没有以管理员身份重新打开：「是否允许」里点了「否」")
	}
	s := New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step = 1
	tt.Frame()
	tt.Frame()
	if err := tt.Click("以管理员身份重新打开"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	if calls != 1 || !tt.HasText("没有以管理员身份重新打开：「是否允许」里点了「否」") {
		t.Fatalf("点了应调 RelaunchAdmin 并显示原因：calls=%d %q", calls, tt.Texts())
	}

	// 有任务在跑：重开会停掉它，不给按钮（#140 review）
	h.Live = "job-1"
	tt.Frame()
	if tt.Click("以管理员身份重新打开") == nil {
		t.Fatal("有任务在跑时不该有按钮")
	}
	h.Live = ""

	// Mac：RelaunchAdmin 为 nil，不出按钮
	s2 := New(f.deps())
	tt2 := ui.NewTester(func(c *ui.Context) { s2.Gate(c, h) }, 1280, 900)
	tt2.Frame()
	s2.step = 1
	tt2.Frame()
	tt2.Frame()
	if tt2.HasText("以管理员身份重新打开") && tt2.Click("以管理员身份重新打开") == nil {
		t.Fatal("没有 RelaunchAdmin 时不该有按钮")
	}
}

// G3（11-26）：以管理员身份重新打开后向导从第 1 步重来。步数存进设置，新的插件实例（重开程序）从存下的那一步接着走。
func TestWizardStepSurvivesRestart(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[]}`})
	_, _ = wizardAt(t, f, h, 2) // 走到第 3 步「关游戏声音」
	if f.s.WizardStep != 2 {
		t.Fatalf("步数没存：%d", f.s.WizardStep)
	}
	s2 := New(f.deps()) // 重开
	tt := ui.NewTester(func(c *ui.Context) { s2.Gate(c, h) }, 1280, 900)
	tt.Frame()
	tt.Frame()
	if s2.step != 2 || !tt.HasText("已静音，下一步") {
		t.Fatalf("重开后应接着第 3 步：step=%d %q", s2.step, tt.Texts())
	}
}

// G3（11-26）：向导跳过了 Key，左下角不能还显示「DeepSeek · deepseek-flash」像配好了一样。
func TestFooterSaysWhenKeyMissing(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", Model: "deepseek-flash", WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[]}`})
	s := New(f.deps())
	tt := ui.NewTester(func(c *ui.Context) { s.footer(c, h) }, 400, 200)
	tt.Frame()
	if !tt.HasText("未配置模型（点击设置）") || tt.HasText("DeepSeek · deepseek-flash") {
		t.Fatalf("没 Key 时要说清楚：%q", tt.Texts())
	}
	f.s.HasKey = true
	tt.Frame()
	if !tt.HasText("DeepSeek · deepseek-flash") {
		t.Fatalf("有 Key 时显示服务商和模型：%q", tt.Texts())
	}
	f.s = Settings{Provider: "codex", WizardDone: true} // 命令行类不要 Key
	tt.Frame()
	if tt.HasText("未配置模型") {
		t.Fatalf("codex 不要 Key：%q", tt.Texts())
	}
}

// N25（G1 第 3 轮 11-26）：打开时磁盘不够，清完空间后「安装」一直是灰的，只能关掉重开。现在点「重新检查」重算。
func TestWizardDiskErrorRechecks(t *testing.T) {
	f := &fake{secrets: map[string]string{}}
	free := false
	d := f.deps()
	d.BootStatus = func(context.Context) BootStatus {
		if !free {
			return BootStatus{Steps: []string{"装 Python 环境"}, Err: "磁盘只剩 1.0 GB，装环境要 3 GB 左右。清掉一些大文件后点「重新检查」"}
		}
		return BootStatus{Steps: []string{"装 Python 环境"}}
	}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s := New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	tt.Frame()
	if !tt.HasText("磁盘只剩 1.0 GB，装环境要 3 GB 左右。清掉一些大文件后点「重新检查」") {
		t.Fatalf("应显示磁盘不够：%q", tt.Texts())
	}
	free = true
	if err := plugintest.ClickButton(tt, "重新检查"); err != nil {
		t.Fatalf("磁盘不够时应有「重新检查」：%v %q", err, tt.Texts())
	}
	tt.Frame()
	tt.Frame()
	if tt.HasText("重新检查") || s.boot.Err != "" {
		t.Errorf("清完空间重新检查后错误应消失：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "安装"); err != nil {
		t.Fatalf("重新检查通过后「安装」应能点：%v", err)
	}
	tt.Frame()
	tt.Frame()
	if !f.ready {
		t.Errorf("点「安装」应真的开始装（BootRun 没被调用）")
	}
}

// N27（G3 第 2 轮）：刚装好环境自己进「连游戏」并试连，但这一页有设备选择，连上后留在本页由用户点「下一步」；
// 「关游戏声音」一个按钮走完。
func TestWizardAdvancesByItself(t *testing.T) {
	f := &fake{secrets: map[string]string{}}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`})
	s := New(f.deps())
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	tt.Frame()
	if err := plugintest.ClickButton(tt, "安装"); err != nil {
		t.Fatalf("装环境：%v %q", err, tt.Texts())
	}
	for range 4 {
		tt.Frame()
	}
	if s.step != 1 || !h.Called("doctor --probe") || !s.deviceConnected() {
		t.Fatalf("装好后应自己进「连游戏」并试连，且不自动跳过选设备：step=%d calls=%v", s.step, h.Calls)
	}
	if err := plugintest.ClickButton(tt, "下一步"); err != nil {
		t.Fatalf("连上后点下一步应进游戏静音：%v %q", err, tt.Texts())
	}
	tt.Frame()
	if s.step != 2 {
		t.Fatalf("点下一步应到「游戏静音」：step=%d", s.step)
	}
	if err := plugintest.ClickButton(tt, "已静音，下一步"); err != nil {
		t.Fatalf("关游戏声音应一个按钮走完：%v %q", err, tt.Texts())
	}
	tt.Frame()
	if s.step != 3 || !s.sound {
		t.Fatalf("应到「配模型」：step=%d", s.step)
	}
	// 退回「连游戏」再试连：也不自己往前跳
	s.step = 1
	tt.Frame()
	s.Probe(h)
	tt.Frame()
	if s.step != 1 {
		t.Errorf("退回来看时不该自动前进：step=%d", s.step)
	}
}

// #154 review：第一次到「连游戏」没连上，退回去再回来重试连上了：不自动前进。
func TestWizardNoAutoAdvanceAfterLeavingConnectStep(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[{"id":"platform","ok":false,"detail":"没连上"}]}`})
	s, tt := wizardAt(t, f, h, 1)
	if s.step != 1 {
		t.Fatalf("没连上不该前进：step=%d", s.step)
	}
	s.step = 0 // 退回去
	tt.Frame()
	s.step = 1 // 再回来
	tt.Frame()
	h.Resp["doctor --probe"] = hiroapi.Result{OK: true, Data: []byte(`{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`)}
	s.Probe(h)
	tt.Frame()
	if s.step != 1 {
		t.Errorf("离开过再回来重试连上，不该自动前进：step=%d", s.step)
	}
}

// #154 review：重开程序从第 3 步之后恢复，退回「连游戏」连上也不自动前进。
func TestWizardRestoredPastConnectNoAutoAdvance(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s.WizardStep = 3
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`})
	s := New(f.deps())
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	tt.Frame()
	if s.step != 3 {
		t.Fatalf("应恢复到第 4 步：step=%d", s.step)
	}
	s.step = 1
	tt.Frame()
	tt.Frame()
	if s.step != 1 {
		t.Errorf("恢复过的向导退回连游戏不该自动前进：step=%d", s.step)
	}
}

// N27（G3 第 3 轮 11-26）：第一次使用不再有「账号密码」这一步（到设置里填），配好模型直接到第一次扫描。
func TestWizardHasNoAccountStep(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	_, tt := wizardAt(t, f, h, 4)
	if tt.HasText("保存游戏账号") || !tt.HasText("开始使用") || !tt.HasText("初始配置") {
		t.Errorf("第 5 步应是首次扫描、没有账号密码：%q", tt.Texts())
	}
	// 旧版存下的步数（原来第一次扫描是第 6 步）：落到最后一步，不越界
	f.s.WizardStep = 5
	s2 := New(f.deps())
	tt2 := ui.NewTester(func(c *ui.Context) { s2.Gate(c, h) }, 1280, 900)
	tt2.Frame()
	tt2.Frame()
	if s2.step != len(steps)-1 {
		t.Errorf("旧步数应落到最后一步：%d", s2.step)
	}
}

// #123 review / CodeRabbit：关游戏成功后侧栏不再显示「已连上」、告诉玩家下次先开游戏；不支持的平台不关也不显示开关。
func TestCloseGameAfterUpdatesConnection(t *testing.T) {
	closeWait = 0
	defer func() { closeWait = 5 * time.Second }()
	old := CloseGameSupported
	defer func() { CloseGameSupported = old }()
	CloseGameSupported = true
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true, CloseGameAfter: true}, secrets: map[string]string{}, ready: true}
	s := New(f.deps())
	on := true
	s.deviceOK, s.device = &on, "DMM 已连上"
	h := plugintest.New(map[string]string{"game close": `{"closed":true}`})
	done := &plugin.JobView{State: "done", Job: &plugin.Job{ID: "j1", Kind: "daily"}}
	s.closeGameAfter(h, done)
	if !h.Called("game close") || s.deviceOK == nil || *s.deviceOK || !strings.Contains(s.device, "游戏已关") || len(h.Posted) != 1 {
		t.Fatalf("关游戏后：called=%v device=%q ok=%v posted=%d", h.Called("game close"), s.device, s.deviceOK, len(h.Posted))
	}
	CloseGameSupported = false
	h2 := plugintest.New(map[string]string{"game close": `{"closed":true}`})
	s.closeGameAfter(h2, done)
	if h2.Called("game close") {
		t.Error("不支持的平台不该关游戏")
	}
	tt := ui.NewTester(func(c *ui.Context) { s.footer(c, h2) }, 260, 400)
	tt.Frame()
	if tt.HasText("跑完关游戏") {
		t.Error("不支持的平台不显示「跑完关游戏」")
	}
}

func TestCloseGameAfterSkipsNonDoneStates(t *testing.T) {
	closeWait = 0
	defer func() { closeWait = 5 * time.Second }()
	old := CloseGameSupported
	defer func() { CloseGameSupported = old }()
	CloseGameSupported = true
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true, CloseGameAfter: true, CloseSelfAfter: true}, secrets: map[string]string{}, ready: true}
	quits := 0
	d := f.deps()
	d.Quit = func() { quits++ }
	s := New(d)
	for _, st := range []string{"failed", "stopped", "lost", "paused"} {
		h := plugintest.New(map[string]string{"game close": `{"closed":true}`})
		s.closeGameAfter(h, &plugin.JobView{State: st, Job: &plugin.Job{ID: "j-" + st, Kind: "hif"}})
		if h.Called("game close") || quits != 0 {
			t.Fatalf("state %s triggered close: game=%v quits=%d", st, h.Called("game close"), quits)
		}
	}
}

// CodeRabbit #197 / #138 review：任务结束时助手还在回复 / 有确认卡在等，不直接放弃关游戏：过一会儿再看；
// 一直忙就发一句没执行（不悄悄不关）；下一项已经开始了就不关。
func TestCloseGameAfterWaitsWhileBusy(t *testing.T) {
	closeWait = 0
	defer func() { closeWait = 5 * time.Second }()
	old := CloseGameSupported
	defer func() { CloseGameSupported = old }()
	CloseGameSupported = true
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true, CloseGameAfter: true}, secrets: map[string]string{}, ready: true}
	s := New(f.deps())
	done := &plugin.JobView{State: "done", Job: &plugin.Job{ID: "j1", Kind: "daily"}}

	// 一直有确认卡在等：重试用完后发一句没执行，不关
	h := plugintest.New(map[string]string{"game close": `{"closed":true}`})
	h.Pending_ = true
	s.closeGameAfter(h, done)
	if h.Called("game close") || len(h.Posted) != 1 {
		t.Fatalf("有确认卡在等不该关游戏，应说一句：called=%v posted=%d", h.Called("game close"), len(h.Posted))
	}

	// 助手忙了几下后空下来：照样关
	h2 := plugintest.New(map[string]string{"game close": `{"closed":true}`})
	h2.Busy_ = true
	n := 0
	h2.OnGo = func() {
		if n++; n == 3 {
			h2.Busy_ = false
		}
	}
	s.closeGameAfter(h2, done)
	if !h2.Called("game close") {
		t.Fatal("助手空下来后应该关游戏")
	}

	// 下一项已经开始：不关
	h3 := plugintest.New(map[string]string{"game close": `{"closed":true}`})
	h3.Busy_, h3.Live = true, "j2"
	s.closeGameAfter(h3, done)
	if h3.Called("game close") || len(h3.Posted) != 0 {
		t.Error("下一项已经开始不该关、也不用说")
	}
}

func TestCloseAfterSkipsManualPreview(t *testing.T) {
	closeWait = 0
	defer func() { closeWait = 5 * time.Second }()
	old := CloseGameSupported
	defer func() { CloseGameSupported = old }()
	CloseGameSupported = true
	f := &fake{s: Settings{CloseGameAfter: true, CloseSelfAfter: true}}
	d := f.deps()
	quits := 0
	d.Quit = func() { quits++ }
	s := New(d)
	h := plugintest.New(map[string]string{
		"game close": `{"closed":true}`, "game preview": `{"enabled":true,"manual":true}`,
	})
	s.closeGameAfter(h, &plugin.JobView{State: "done", Job: &plugin.Job{ID: "j1", Kind: "hif"}})
	if h.Called("game close") || quits != 0 || len(h.Posted) != 1 {
		t.Fatalf("已接管不应关闭游戏或助手：game=%v quits=%d posted=%d", h.Called("game close"), quits, len(h.Posted))
	}
}

// CodeRabbit #138：关游戏那段时间里又弹了确认卡，关游戏成功后不关助手（说一句原因）；没有新动静时照常关。
func TestCloseSelfAfterRechecksBeforeQuit(t *testing.T) {
	closeWait = 0
	defer func() { closeWait = 5 * time.Second }()
	old := CloseGameSupported
	defer func() { CloseGameSupported = old }()
	CloseGameSupported = true
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true, CloseGameAfter: true, CloseSelfAfter: true}, secrets: map[string]string{}, ready: true}
	quits := 0
	d := f.deps()
	d.Quit = func() { quits++ }
	s := New(d)
	done := &plugin.JobView{State: "done", Job: &plugin.Job{ID: "j1", Kind: "daily"}}

	h := plugintest.New(map[string]string{"game close": `{"closed":true}`})
	n := 0
	h.OnGo = func() {
		if n++; n == 2 { // 第 2 次 Go 是关游戏：这时用户又发起了一项、弹了确认卡
			h.Pending_ = true
		}
	}
	s.closeGameAfter(h, done)
	if !h.Called("game close") || quits != 0 {
		t.Fatalf("关了游戏，但有新的确认卡不该关助手：called=%v quits=%d", h.Called("game close"), quits)
	}

	h2 := plugintest.New(map[string]string{"game close": `{"closed":true}`})
	s.closeGameAfter(h2, done)
	if quits != 1 {
		t.Errorf("没有新动静应关助手：quits=%d", quits)
	}
}

// 11-27：设置页「培育」一节（LIVE / 照片、未读剧情、没过线重打、H.I.F）：看得到、点了存进设置。
func TestProduceSectionSaves(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 3600)
	tt.Frame()
	for _, s := range []string{"培育结束后的 LIVE", "播放 LIVE · 手选照片", "未读剧情", "最多再挑战"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q", s)
		}
	}
	if err := tt.Click("跳过 LIVE · 手选照片"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if err := tt.Click("暂停等待"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.s.Live != "pick" || f.s.UnreadStory != "stop" {
		t.Errorf("存的是 live=%q unread=%q", f.s.Live, f.s.UnreadStory)
	}
}

// G5（11-28）：程序和界面版本不一致时，运行环境一节说清楚并给「更新运行环境」；有任务在跑时按钮不能点；更新完提示消失。
func TestUpgradeEnvWhenProgramIsBehind(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	behind := "程序还是 0.1.1-rc.9 版，界面已经是 0.1.1 版"
	d := f.deps()
	d.BootStatus = func(context.Context) BootStatus { return BootStatus{Ready: true, Behind: behind} }
	upgraded := 0
	d.BootUpgrade = func(_ context.Context, onLine func(string)) error {
		upgraded++
		onLine("下载和界面同版本的程序…")
		behind = ""
		return nil
	}
	s := New(d)
	p := s.Plugin()
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 2600)
	tt.Frame()
	tt.Frame()
	if !tt.HasText(behind) {
		t.Fatalf("没说版本不一致：%q", tt.Texts())
	}
	for _, set := range []func(bool){func(on bool) { h.Live = map[bool]string{true: "job-1"}[on] }, func(on bool) { h.Pending_ = on }} {
		set(true)
		tt.Frame()
		_ = plugintest.ClickButton(tt, "更新运行环境")
		tt.Frame()
		if upgraded != 0 || !tt.HasText("当前有任务运行中，请结束后再更新。") {
			t.Fatalf("有任务在跑 / 正在开局时不能更新：upgraded=%d %q", upgraded, tt.Texts())
		}
		set(false)
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, "更新运行环境"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	for i := 0; i < 4; i++ {
		tt.Frame()
	}
	if upgraded != 1 || !tt.HasText("更新完成") || tt.HasText("程序还是 0.1.1-rc.9") {
		t.Errorf("更新后应提示完成、不再说不一致：upgraded=%d %q", upgraded, tt.Texts())
	}
}

func TestSettingsTabSwitchAndRoute(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	s := New(f.deps())
	p := s.Plugin()
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	route := ""
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, route) }), 640, 1200)
	tt.Frame()
	if !tt.HasText("启动默认页") || tt.HasText("测试连接") {
		t.Fatalf("默认应显示常规与培育页：%q", tt.Texts())
	}
	if err := tt.Click("AI 模型"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("测试连接") || tt.HasText("启动默认页") {
		t.Fatalf("切到 AI 模型 tab 失败：%q", tt.Texts())
	}
	route = "game"
	tt.Frame()
	if !tt.HasText("检测连接") {
		t.Fatalf("route=game 应直达游戏与账号 tab：%q", tt.Texts())
	}
	route = "env"
	tt.Frame()
	if !tt.HasText("更新资料库") {
		t.Fatalf("route=env 应直达运行环境 tab：%q", tt.Texts())
	}
}

// 11-28：所有「等你」统一一个时间；没设显示 1 分钟，点了存秒数，说明文字跟着变。
func TestUserWaitSetting(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 3600)
	tt.Frame()
	if !tt.HasText("等待时间") || !tt.HasText("1 分钟") {
		t.Fatal("没有「等待时间」")
	}
	if err := tt.Click("3 分钟"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.s.UserWait != "180" {
		t.Errorf("存的是 user_wait=%q", f.s.UserWait)
	}
	if !tt.HasText("再挑战前等待 3 分钟供手动接管") {
		t.Error("说明没跟着改")
	}
}

// N101（11-29 Mac G1r8）：Mac 上初星助手没有「辅助功能」权限时，横屏 LIVE 进不了全屏、黑屏停机。连游戏这一步就要开好：
// 给「打开系统设置」（调 doctor --ask-accessibility），并在等的时候自动重测；开好后连上、向导自己进下一步。
func TestWizardConnectAsksAccessibilityAndRechecks(t *testing.T) {
	need := `{"id":"platform","ok":false,"detail":"Mac · PlayCover：已连接，但初星助手还没有「辅助功能」权限（横屏 LIVE 要用它让游戏窗口进全屏）","next":"点「打开系统设置」","need_accessibility":true}`
	good := `{"id":"platform","ok":true,"detail":"Mac · PlayCover：已连接，画面 720×1280"}`
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[` + need + `]}`,
		"doctor --ask-accessibility": `{"accessibility":false}`})
	var pending []func()
	old := scheduleRecheck
	scheduleRecheck = func(_ plugin.Host, _ time.Duration, f func()) { pending = append(pending, f) }
	defer func() { scheduleRecheck = old }()
	s := New(f.deps())
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step = 1
	s.Probe(h)
	tt.Frame()
	if err := tt.Click("打开系统设置"); err != nil {
		t.Fatalf("缺辅助功能权限时要有「打开系统设置」：%v %q", err, tt.Texts())
	}
	tt.Frame()
	if !h.Called("doctor --ask-accessibility") {
		t.Fatalf("点了应申请权限：%v", h.Calls)
	}
	if len(pending) == 0 {
		t.Fatal("缺权限时应排一次重测")
	}
	// 用户在系统设置里打开了：下一次重测自动连上，停在本页等待用户确认设备后点「下一步」
	h.Resp["doctor --probe"] = hiroapi.Result{OK: true, Data: json.RawMessage(`{"items":[` + good + `]}`)}
	next := pending[len(pending)-1]
	pending = nil
	next()
	tt.Frame()
	tt.Frame()
	if s.step != 1 || !s.deviceConnected() || !tt.HasText("下一步") {
		t.Fatalf("开好权限后应自动连上并停在连接游戏页供点下一步，现在第 %d 步：%q", s.step, tt.Texts())
	}
	if len(pending) != 0 {
		t.Fatalf("连上以后不该再排重测：%d", len(pending))
	}
}

// N101 审查：向导走完后在设置页点「打开系统设置」也要接着试连、开好权限后自动变成已连接（原来设置页点了不重测）。
func TestSettingsPageAccessibilityButtonRechecks(t *testing.T) {
	need := `{"id":"platform","ok":false,"detail":"Mac · PlayCover：已连接，但初星助手还没有「辅助功能」权限","next":"点「打开系统设置」","need_accessibility":true}`
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s.WizardDone = true
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[` + need + `]}`,
		"doctor --ask-accessibility": `{"accessibility":true}`})
	var pending []func()
	old := scheduleRecheck
	scheduleRecheck = func(_ plugin.Host, _ time.Duration, f func()) { pending = append(pending, f) }
	defer func() { scheduleRecheck = old }()
	s := New(f.deps())
	s.Probe(h)
	if len(pending) != 0 {
		t.Fatalf("向导走完、没点按钮时不该一直重测：%d", len(pending))
	}
	tt := ui.NewTester(func(c *ui.Context) { s.deviceLine(c, h) }, 1280, 900)
	tt.Frame()
	if err := tt.Click("打开系统设置"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	if !h.Called("doctor --ask-accessibility") || len(pending) != 1 {
		t.Fatalf("点了应申请并排一次重测：calls=%v pending=%d", h.Calls, len(pending))
	}
	s.Probe(h) // 手动「检测连接」：不叠第二条重测
	if len(pending) != 1 {
		t.Fatalf("已排了重测，别的入口不该再排：%d", len(pending))
	}
	h.Resp["doctor --probe"] = hiroapi.Result{OK: true, Data: json.RawMessage(`{"items":[{"id":"platform","ok":true,"detail":"Mac · PlayCover：已连接，画面 720×1280"}]}`)}
	pending[0]()
	if s.deviceOK == nil || !*s.deviceOK {
		t.Fatalf("开好权限后应连上：%q", s.device)
	}
}

// CodeRabbit #244：向导停在「连接游戏」、一直没开权限时，不一直每 3 秒起进程连游戏：accessibilityWait 之后放慢，
// accessibilityWaitSlow 之后停（N127：原来 2 分钟就停，用户晚开权限向导就不动了）。
func TestWizardAccessibilityRecheckStopsAfterWait(t *testing.T) {
	need := `{"id":"platform","ok":false,"detail":"Mac · PlayCover：已连接，但初星助手还没有「辅助功能」权限","next":"点「打开系统设置」","need_accessibility":true}`
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[` + need + `]}`})
	var pending []func()
	old := scheduleRecheck
	scheduleRecheck = func(_ plugin.Host, _ time.Duration, f func()) { pending = append(pending, f) }
	defer func() { scheduleRecheck = old }()
	s := New(f.deps())
	s.step = 1
	s.Probe(h)
	if len(pending) != 1 {
		t.Fatalf("向导里缺权限应排重测：%d", len(pending))
	}
	h.At = h.At.Add(accessibilityWait - time.Second)
	next := pending[0]
	pending = nil
	next()
	if len(pending) != 1 {
		t.Fatalf("还没到时限应接着重测：%d", len(pending))
	}
	h.At = h.At.Add(accessibilityWaitSlow)
	next = pending[0]
	pending = nil
	next()
	if len(pending) != 0 {
		t.Fatalf("过了时限不该再排重测：%d", len(pending))
	}
	// 点了「打开系统设置」再给一段
	s.axAskedAt = h.Now()
	s.Probe(h)
	if len(pending) != 1 {
		t.Fatalf("点了按钮后应重新开始重测：%d", len(pending))
	}
}

// N127（G1r11 rc.19）：用户在系统设置里开辅助功能晚于 accessibilityWait，向导原来就不再重测，要点「检测连接」才过。
// 之后改成慢速重测（accessibilityRecheckSlow），开好后照样自动连上并停止重测。
func TestWizardAccessibilityLateGrantStillContinues(t *testing.T) {
	need := `{"id":"platform","ok":false,"detail":"Mac · PlayCover：已连接，但初星助手还没有「辅助功能」权限","next":"点「打开系统设置」","need_accessibility":true}`
	good := `{"id":"platform","ok":true,"detail":"Mac · PlayCover：已连接，画面 720×1280"}`
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[` + need + `]}`})
	var pending []func()
	var delays []time.Duration
	old := scheduleRecheck
	scheduleRecheck = func(_ plugin.Host, d time.Duration, f func()) {
		pending, delays = append(pending, f), append(delays, d)
	}
	defer func() { scheduleRecheck = old }()
	s := New(f.deps())
	s.step = 1
	s.Probe(h)
	if len(delays) != 1 || delays[0] != accessibilityRecheck {
		t.Fatalf("刚发现缺权限时按 accessibilityRecheck 重测：%v", delays)
	}
	// 5 分钟后还没开：照样重测，只是放慢
	h.At = h.At.Add(5 * time.Minute)
	next := pending[0]
	pending = nil
	next()
	if len(delays) != 2 || delays[1] != accessibilityRecheckSlow {
		t.Fatalf("过了 accessibilityWait 应慢速接着重测：%v", delays)
	}
	// 这时用户开好了：下一次重测连上，停在本页等待用户确认设备
	h.Resp["doctor --probe"] = hiroapi.Result{OK: true, Data: json.RawMessage(`{"items":[` + good + `]}`)}
	next = pending[0]
	pending = nil
	next()
	if s.step != 1 || !s.deviceConnected() {
		t.Fatalf("晚开权限也应自动连上并留在当前页，现在第 %d 步 connected=%v", s.step, s.deviceConnected())
	}
	if len(pending) != 0 {
		t.Fatalf("连上以后不该再排重测：%d", len(pending))
	}
}

func TestDmmGameDirAndComponentControls(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{WizardDone: true, DmmGameDir: `E:\game\gakumas`}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[]}`})
	d := f.deps()
	var actions []string
	d.DmmComponent = func(_ context.Context, action, gameDir string, _ bool) (DmmComponentStatus, error) {
		actions = append(actions, action+":"+gameDir)
		return DmmComponentStatus{OK: true, Action: action, GameDir: gameDir, Status: "committed"}, nil
	}
	s := New(d)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "game") }), 620, 1200)
	s.dmmDir = `D:\games\gakumas`
	if err := plugintest.ClickButton(tt, "保存游戏目录"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	if f.s.DmmGameDir != `D:\games\gakumas` {
		t.Fatalf("保存 DmmGameDir 失败：%q", f.s.DmmGameDir)
	}
	for _, btn := range []string{"检查组件状态", "验证并提交", "回滚组件版本"} {
		if err := plugintest.ClickButton(tt, btn); err != nil {
			t.Fatalf("%s: %v %q", btn, err, tt.Texts())
		}
		tt.Frame()
	}
	if len(actions) != 3 || actions[0] != `status:D:\games\gakumas` || actions[1] != `verify:D:\games\gakumas` || actions[2] != `rollback:D:\games\gakumas` {
		t.Fatalf("组件动作回调不符合预期：%v", actions)
	}
}

func TestDmmInstallAndConflictTakeoverBoundaries(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{WizardDone: true, DmmGameDir: `E:\game\gakumas`}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[]}`})
	d := f.deps()
	var calls []string
	var nextStatus DmmComponentStatus
	d.DmmComponent = func(_ context.Context, action, gameDir string, takeover bool) (DmmComponentStatus, error) {
		calls = append(calls, fmt.Sprintf("%s:%s:takeover=%v", action, gameDir, takeover))
		return nextStatus, nil
	}
	s := New(d)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "game") }), 620, 1200)

	// 1. 常规 install 默认不带 takeover，遇到普通第三方冲突后显示「确认接管并安装」
	nextStatus = DmmComponentStatus{
		OK: false, Action: "install", Conflicts: []string{"version.dll"}, Error: "存在冲突",
	}
	if err := plugintest.ClickButton(tt, "安装组件"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	nextStatus = DmmComponentStatus{OK: true, Action: "install", Status: "pending_verify"}
	if err := plugintest.ClickButton(tt, "确认接管并安装"); err != nil {
		t.Fatalf("普通冲突应展示接管按钮：%v %q", err, tt.Texts())
	}
	tt.Frame()

	// 2. 非原版日文冲突禁止提供接管按钮
	nextStatus = DmmComponentStatus{
		OK: false, Action: "install", NonJpConflicts: []string{"localify.dll"}, Error: "非原版日文冲突",
	}
	if err := plugintest.ClickButton(tt, "安装组件"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	for _, txt := range tt.Texts() {
		if txt == "确认接管并安装" {
			t.Fatalf("非原版日文冲突禁止出现接管按钮：%q", tt.Texts())
		}
	}
	want := []string{
		`install:E:\game\gakumas:takeover=false`,
		`install:E:\game\gakumas:takeover=true`,
		`install:E:\game\gakumas:takeover=false`,
	}
	if strings.Join(calls, "|") != strings.Join(want, "|") {
		t.Fatalf("install 调用序列不符合预期：got=%v want=%v", calls, want)
	}
}

// 11-30 首页：游戏连接的准备状态。刚打开还没结果时不给下一步（首页不闪「第一次用」）；没连上后再检测写「检测中」。
func TestChecksGameStates(t *testing.T) {
	h := plugintest.New(map[string]string{})
	s := New(Deps{Settings: func() Settings { return Settings{Provider: "deepseek", HasKey: true} }})
	g := s.checks(h)[0]
	if g.OK || g.Fix != "" {
		t.Errorf("还没结果：%+v", g)
	}
	no := false
	s.deviceOK = &no
	s.probedAt = h.Now()
	g = s.checks(h)[0]
	if g.OK || g.Fix != "检测连接" || g.Busy || !strings.HasPrefix(g.Value, "刚检测过，还是没连上") {
		t.Errorf("没连上：%+v", g)
	}
	s.probing = true
	g = s.checks(h)[0]
	if g.OK || g.Fix != "检测连接" || !g.Busy {
		t.Errorf("再检测中：%+v", g)
	}
	h.Live = "j1"
	if g = s.checks(h)[0]; !g.OK {
		t.Errorf("任务在跑不检测：%+v", g)
	}
}

// 11-30 界面美化：向导「连接游戏」没连上时主按钮是检测连接、下一步降成「先跳过」（照样能往下走）；
// 「配置模型」这一步只有一个橙色按钮（不再有「保存」），没填 Key 时写为什么点不了。
func TestWizardPolish(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[{"id":"platform","ok":false,"detail":"没找到游戏窗口"}]}`})
	s := New(f.deps())
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step = 1
	for i := 0; i < 3; i++ {
		tt.Frame()
	}
	if !tt.HasText("检测连接") || !tt.HasText("先跳过") || tt.HasText("下一步") {
		t.Fatalf("没连上：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "先跳过"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if s.step != 2 {
		t.Errorf("先跳过要往下走：第 %d 步", s.step)
	}
	s.step, s.key = 3, ""
	tt.Frame()
	exact := false
	for _, x := range tt.Texts() {
		exact = exact || x == "保存"
	}
	if exact || !tt.HasText("先粘贴 API Key，或点「跳过」") {
		t.Errorf("配置模型：%q", tt.Texts())
	}
}

// 用户 11-30 定：「重装运行环境」点了先问一次，写清后果；取消什么都不做，确认才重跑安装。
func TestReinstallAsksFirst(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	resets, runs := 0, 0
	d := f.deps()
	d.BootReset = func() error { resets++; return nil }
	d.BootRun = func(context.Context, func(string)) error { runs++; f.ready = true; return nil }
	s := New(d)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 2400)
	tt.Frame()
	tt.Frame()
	if err := plugintest.ClickButton(tt, "重装运行环境"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	if resets != 0 || runs != 0 || !tt.HasText("确认重装运行环境？") || !tt.HasText("游戏数据顺带检查更新") || !tt.HasText("中途失败要联网重试") {
		t.Fatalf("点了先问、写清后果，不直接重装：reset %d run %d %q", resets, runs, tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "取消"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if resets != 0 || runs != 0 || tt.HasText("确认重装运行环境？") {
		t.Errorf("取消什么都不做：reset %d run %d", resets, runs)
	}
	if err := plugintest.ClickButton(tt, "重装运行环境"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, "确认重装"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if resets != 1 || runs != 1 {
		t.Errorf("确认后才重装：reset %d run %d", resets, runs)
	}
}

// #272 复审：等确认的重装提示在安装中 / 游戏数据更新中自动收起；切走「运行环境」分页也收起。
func TestReinstallAskCollapses(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s := New(f.deps())
	p := s.Plugin()
	route := "env"
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, route) }), 560, 2400)
	tt.Frame()
	tt.Frame()
	ask := func() {
		t.Helper()
		if err := plugintest.ClickButton(tt, "重装运行环境"); err != nil {
			t.Fatalf("%v %q", err, tt.Texts())
		}
		tt.Frame()
		if !tt.HasText("确认重装") {
			t.Fatalf("要先出确认：%q", tt.Texts())
		}
	}
	for _, c := range []struct {
		name string
		set  func(bool)
	}{
		{"游戏数据更新中", func(v bool) { s.data.updating = v }},
		{"安装中", func(v bool) { s.booting = v }},
	} {
		ask()
		c.set(true)
		tt.Frame()
		if tt.HasText("确认重装") {
			t.Errorf("%s：提示要收起", c.name)
		}
		c.set(false)
		tt.Frame()
		if tt.HasText("确认重装") {
			t.Errorf("%s 结束后不该自己又冒出来", c.name)
		}
	}
	ask()
	route = "general"
	tt.Frame()
	route = "env"
	tt.Frame()
	tt.Frame()
	if tt.HasText("确认重装") {
		t.Error("切走分页再回来，提示要收起")
	}
}

// 12-03 用户定：独立考试引擎（gakumas-engine）是可选的实验功能、默认关；种子还原是它下面另一个子开关、也默认关，
// 文案写明会反推随机种子、用了的对局单独标记。
func TestExamUINetIndependentToggles(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true, ExamEngineGakumas: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 4200)
	tt.Frame()
	if f.s.ExamUINetOff || f.s.ExamUINetResident {
		t.Fatalf("缺省应开启 UINet、关闭常驻：%+v", f.s)
	}
	for _, label := range []string{examUINetResidentLabel, examUINetLabel} {
		if err := tt.Click(label); err != nil {
			t.Fatal(err)
		}
		tt.Frame()
	}
	if !f.s.ExamUINetOff || !f.s.ExamUINetResident || !f.s.ExamEngineGakumas {
		t.Fatalf("关闭 UINet 应保留常驻偏好和独立考试引擎：%+v", f.s)
	}
	if err := tt.Click(examUINetResidentLabel); err == nil {
		tt.Frame()
	}
	if !f.s.ExamUINetResident {
		t.Fatal("UINet 关闭时常驻开关置灰，不应改变已存偏好")
	}
}

// 本分支禁用种子还原：独立考试引擎默认关、可勾选；种子还原始终置灰且不可保存为真。
func TestExamEngineToggles(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 4200)
	tt.Frame()
	if f.s.ExamEngineGakumas || f.s.ExamEngineSeedlock {
		t.Fatalf("缺省应都关：%+v", f.s)
	}
	for _, s := range []string{examEngineLabel, examEngineSeedlockLabel} {
		if !tt.HasText(s) {
			t.Fatalf("设置里没有 %q：%q", s, tt.Texts())
		}
	}
	texts := strings.Join(tt.Texts(), "\n")
	for _, want := range []string{"实验功能", "默认关闭", "已禁用种子还原"} {
		if !strings.Contains(texts, want) {
			t.Errorf("文案里没写 %q", want)
		}
	}
	_ = tt.Click(examEngineSeedlockLabel)
	tt.Frame()
	if f.s.ExamEngineSeedlock || f.s.ExamEngineGakumas {
		t.Fatalf("禁用状态下子开关点不动、不保存：%+v", f.s)
	}
	if err := tt.Click(examEngineLabel); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !f.s.ExamEngineGakumas {
		t.Fatalf("勾上应保存：%+v", f.s)
	}
	_ = tt.Click(examEngineSeedlockLabel)
	tt.Frame()
	if f.s.ExamEngineSeedlock {
		t.Fatalf("引擎开着时种子还原也必须保持禁用：%+v", f.s)
	}
	if err := tt.Click(examEngineLabel); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.s.ExamEngineGakumas || f.s.ExamEngineSeedlock {
		t.Fatalf("取消勾选应保存：%+v", f.s)
	}
}

// 审查日程探测照旧用 exam_schedule_probe（缺省关），不被引擎开关带动。
func TestExamEngineDoesNotTouchScheduleProbe(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 4200)
	tt.Frame()
	if err := tt.Click(examEngineLabel); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.s.ExamScheduleProbe {
		t.Fatalf("勾引擎不应带开日程探测：%+v", f.s)
	}
}

// 设计 2026-12-04「两种模式」：AI 模型页两个开关，缺省都开，取消勾选才记成关
func TestAIModeToggles(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "model") }, 760, 2800)
	tt.Frame()
	if err := tt.Click("AI 模型"); err != nil {
		t.Fatalf("没有 AI 模型标签：%v", err)
	}
	tt.Frame()
	for _, l := range []string{produceAILabel, assistantLabel} {
		if err := tt.Click(l); err != nil {
			t.Fatalf("AI 模型页没有「%s」：%v %q", l, err, tt.Texts())
		}
		tt.Frame()
	}
	if !f.s.ProduceAIOff || !f.s.AssistantOff {
		t.Fatalf("取消勾选后应记成关：%+v", f.s)
	}
}

// 设计 2026-12-04「看截图」：「出错分析附截图」缺省开，取消勾选记 error_shots_to_model_off
func TestAIShotsToggle(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "model") }, 760, 2800)
	tt.Frame()
	_ = tt.Click("AI 模型")
	tt.Frame()
	if err := tt.Click(aiShotsLabel); err != nil {
		t.Fatalf("AI 模型页没有「%s」：%v", aiShotsLabel, err)
	}
	tt.Frame()
	if !f.s.ErrorShotsToModelOff {
		t.Fatalf("取消勾选后应记成关：%+v", f.s)
	}
}

// N234（12-06 Mac）：试连失败过、之后任务正常跑完：任务结束时再试连一次，不再一直挂着「还是没连上」。
func TestReprobeAfterJobClearsStaleDisconnected(t *testing.T) {
	closeWait = 0
	defer func() { closeWait = 5 * time.Second }()
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	s := New(f.deps())
	off := false
	s.deviceOK, s.device, s.probedAt = &off, "未连接游戏（点击重试）", time.Now()
	h := plugintest.New(map[string]string{"doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`})
	s.Plugin().OnJobEnd(h, "j1", &plugin.JobView{State: "done", Job: &plugin.Job{ID: "j1", Kind: "nia"}})
	if !h.Called("doctor --probe") || s.deviceOK == nil || !*s.deviceOK {
		t.Fatalf("任务结束后应再试连一次并连上：called=%v ok=%v device=%q", h.Called("doctor --probe"), s.deviceOK, s.device)
	}
	for _, c := range s.checks(h) {
		if c.Name == "游戏" && (!c.OK || strings.Contains(c.Value, "还是没连上")) {
			t.Errorf("首页游戏一项还在说没连上：%+v", c)
		}
	}
}

// 已连上 / 任务还在跑 / 跑完关游戏开着：不额外试连。
func TestReprobeAfterJobSkips(t *testing.T) {
	closeWait = 0
	defer func() { closeWait = 5 * time.Second }()
	old := CloseGameSupported
	defer func() { CloseGameSupported = old }()
	probe := map[string]string{"doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`}
	done := &plugin.JobView{State: "done", Job: &plugin.Job{ID: "j1", Kind: "nia"}}

	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	s := New(f.deps())
	on := true
	s.deviceOK = &on
	h := plugintest.New(probe)
	s.reprobeAfterJob(h, done)
	if h.Called("doctor --probe") {
		t.Error("已连上不该再试连")
	}

	off := false
	s.deviceOK = &off
	h2 := plugintest.New(probe)
	s.reprobeAfterJob(h2, &plugin.JobView{State: "running", Job: &plugin.Job{ID: "j1", Kind: "nia"}})
	if h2.Called("doctor --probe") {
		t.Error("任务没结束不该试连")
	}

	CloseGameSupported = true
	f.s.CloseGameAfter = true
	h3 := plugintest.New(probe)
	s.reprobeAfterJob(h3, done)
	if h3.Called("doctor --probe") {
		t.Error("跑完关游戏开着时不该试连")
	}
}

// N259（12-07 Mac）：试连结果是「连上了、差辅助功能权限」时，首页 / 对话顶上照写这个原因，修复按钮去「设置 → 游戏与账号」；
// 原来写「打开学マス并停在首页；PlayCover 里要打开 maaTools 开关」，看不出是权限的事。
func TestChecksGameNeedsPermission(t *testing.T) {
	h := plugintest.New(map[string]string{})
	s := New(Deps{Settings: func() Settings { return Settings{Provider: "deepseek", HasKey: true} }})
	no := false
	s.deviceOK = &no
	s.probedAt = h.Now()
	detail := "Mac · PlayCover：已连接，但初星助手还没有「辅助功能」权限（横屏 LIVE 要用它让游戏窗口进全屏）"
	s.doctor = map[string]doctorItem{"platform": {ID: "platform", OK: &no, Detail: detail, NeedAccessibility: true}}
	g := s.checks(h)[0]
	if g.OK || g.Value != detail || g.Fix != "去设置" || g.Run == nil {
		t.Fatalf("差权限要照写原因：%+v", g)
	}
	g.Run(h)
	if h.Panel != [2]string{"settings", "game"} {
		t.Errorf("「去设置」应打开游戏与账号：%v", h.Panel)
	}
	// 上次就是从 game 进的设置、之后手动切到别的标签：再点「去设置」也要回到游戏与账号（CodeRabbit #426：lastRoute 一样时不切标签）
	s.lastRoute, s.tab = "game", 0
	g.Run(h)
	if s.lastRoute != "" {
		t.Errorf("「去设置」要清掉 lastRoute，让设置页按 game 重新选标签：%q", s.lastRoute)
	}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { s.panel(c, h, "game") }), 560, 1200)
	tt.Frame()
	if s.tab != 2 {
		t.Errorf("重复进设置也要选中游戏与账号：tab=%d", s.tab)
	}
	// 别的原因（真没连上）照旧
	s.doctor = map[string]doctorItem{"platform": {ID: "platform", OK: &no, Detail: "Mac · PlayCover：无法连接游戏（timeout）"}}
	g = s.checks(h)[0]
	if g.Fix != "检测连接" || !strings.HasPrefix(g.Value, "刚检测过，还是没连上") {
		t.Errorf("真没连上照旧：%+v", g)
	}
	// 任务在跑时照旧写「任务进行中」
	s.doctor = map[string]doctorItem{"platform": {ID: "platform", OK: &no, Detail: detail, NeedAccessibility: true}}
	h.Live = "j1"
	if g = s.checks(h)[0]; !g.OK {
		t.Errorf("任务在跑：%+v", g)
	}
}

// N265（12-07 Mac）：试连结果是「已连接、只差辅助功能权限」时，侧栏底部和给 AI 的上下文原来写「未连接游戏（点击重试）」，
// AI 据此不肯续跑（「游戏没连上，maaTools 截不到画面」）、说要先连上游戏才能自检。现在照写「已连接（差辅助功能权限）」，
// 上下文说明只影响横屏 LIVE 进全屏、开局 / 续跑 / 扫描都能连游戏。deviceOK 仍是 false（向导 / 确认卡照旧提醒去开权限）。
func TestDeviceContextConnectedButNeedsAccessibility(t *testing.T) {
	need := `{"id":"platform","ok":false,"detail":"Mac · PlayCover：已连接，但初星助手还没有「辅助功能」权限（横屏 LIVE 要用它让游戏窗口进全屏）","need_accessibility":true}`
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[` + need + `]}`})
	s := New(f.deps())
	s.Probe(h)
	ctx := s.deviceContext()
	if strings.Contains(ctx, "未连接") || !strings.Contains(ctx, "已连接") || !strings.Contains(ctx, "辅助功能") || !strings.Contains(ctx, "续跑") {
		t.Fatalf("上下文要写已连接、差权限、只影响横屏 LIVE：%q", ctx)
	}
	if s.deviceConnected() {
		t.Error("差权限时 deviceOK 仍是 false（向导、确认卡照旧提醒）")
	}
	tt := ui.NewTester(func(c *ui.Context) { s.footer(c, h) }, 400, 200)
	tt.Frame()
	if tt.HasText("未连接游戏（点击重试）") || !tt.HasText("Mac · PlayCover 已连接（差辅助功能权限）") {
		t.Errorf("侧栏底部：%q", tt.Texts())
	}
	// 再测一次出错（真断开）：不能沿用上次「差辅助功能」的诊断写「游戏连得上」（CodeRabbit #435）
	delete(h.Resp, "doctor --probe")
	delete(h.Resp, "doctor")
	s.Probe(h)
	if ctx := s.deviceContext(); strings.Contains(ctx, "连得上") || strings.Contains(ctx, "差辅助功能") {
		t.Errorf("重测出错后要按本次结果写：%q", ctx)
	}
}

// 12-07 用户定：GKMS 育成插件随包、装了就默认启用；设置里一个开关，缺省开（存成 gkms_off=false），取消勾选存 gkms_off=true。
func TestGkmsToggle(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 4200)
	tt.Frame()
	if f.s.GkmsOff {
		t.Fatal("缺省应开着")
	}
	texts := strings.Join(tt.Texts(), "\n")
	for _, want := range []string{gkmsLabel, "默认开", "没装时这一项不起作用"} {
		if !strings.Contains(texts, want) {
			t.Errorf("设置里没写 %q", want)
		}
	}
	if err := tt.Click(gkmsLabel); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !f.s.GkmsOff {
		t.Fatalf("取消勾选应存 gkms_off：%+v", f.s)
	}
	if err := tt.Click(gkmsLabel); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.s.GkmsOff {
		t.Fatalf("再勾上应恢复：%+v", f.s)
	}
}

// #454（12-08 matto 定）：「回忆扫描从断点接着扫」缺省开，取消勾选存 memory_scan_resume_off
func TestMemoryScanResumeToggle(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 760, 2800)
	tt.Frame()
	if f.s.MemoryScanResumeOff {
		t.Fatal("缺省应开")
	}
	if err := tt.Click(memoryScanResumeLabel); err != nil {
		t.Fatalf("设置里没有断点续扫开关：%v %q", err, tt.Texts())
	}
	tt.Frame()
	if !f.s.MemoryScanResumeOff {
		t.Fatalf("取消勾选后应记成关：%+v", f.s)
	}
}
