package settings

import (
	"context"
	"errors"
	"image/color"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// #267 审查：设置与向导美化之后补的测试（原来改回去也全绿的几处）。

// 不要 Key 的三种（Codex / Claude 命令行、不使用模型）：「下一步」能点，点了把选择存下来再往下走（去掉「保存」后这三种原来存不下来）。
// Codex / Claude 存下后还要测通才往下走（#649 审查，测不通留在这一步见 TestWizardCLIProviderNextTests）；不使用模型不测。
func TestWizardModelNoKeyProvidersSaveAndAdvance(t *testing.T) {
	for _, prov := range []string{"none", "codex", "claude"} {
		f := &fake{secrets: map[string]string{}, ready: true}
		f.s = Settings{Provider: "deepseek", Model: "deepseek-chat"} // 先前选过 DeepSeek
		h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
		d := f.deps()
		d.Test = func(context.Context) (bool, string) { return true, "模型回答：好" }
		s := New(d)
		tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
		tt.Frame()
		s.step = 3
		tt.Frame() // 表单先按存着的设置（DeepSeek）填好，再换服务商
		s.provider, s.key = prov, ""
		tt.Frame()
		if tt.HasText("先粘贴 API Key") {
			t.Errorf("%s：不要 Key，不该叫人粘 Key：%q", prov, tt.Texts())
		}
		if err := plugintest.ClickButton(tt, "下一步"); err != nil {
			t.Fatalf("%s：%v", prov, err)
		}
		tt.Frame()
		tt.Frame()
		if f.s.Provider != prov || f.s.Model != "" || s.step != 4 {
			t.Errorf("%s：要存下选择（不带上一家的模型名）并进下一步：存的 %q %q，第 %d 步", prov, f.s.Provider, f.s.Model, s.step)
		}
	}
}

// 要 Key 又没填：「下一步」灰着点不动，原因写在按钮行上面（不和按钮挤一行）。
func TestWizardModelNextDisabledWithoutKey(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s, tt := wizardAt(t, f, h, 3)
	s.provider, s.key = "deepseek", ""
	tt.Frame()
	_ = plugintest.ClickButton(tt, "下一步")
	tt.Frame()
	if s.step != 3 {
		t.Errorf("没填 Key 不能往下走：第 %d 步", s.step)
	}
	note, ok1 := tt.Find("先粘贴 API Key，或点「跳过」")
	next, ok2 := tt.Find("下一步")
	if !ok1 || !ok2 || note.Y+note.H > next.Y {
		t.Errorf("原因要在按钮行上面：%v %v", note, next)
	}
}

// 第 2 步已连上：「重新检测」是次按钮，「下一步」是主按钮；没连上时「检测连接」是主按钮。连接那一行不写侧栏的「（点击重试）」。
func TestWizardConnectButtons(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[{"id":"platform","ok":false,"detail":"没找到游戏窗口"}]}`})
	s, tt := wizardAt(t, f, h, 1)
	for i := 0; i < 3; i++ {
		tt.Frame()
	}
	for _, x := range tt.Texts() {
		if strings.Contains(x, "点击重试）") {
			t.Errorf("连接那一行点不了，不写「（点击重试）」：%q", x)
		}
	}
	if !isPrimary(t, tt, "检测连接") {
		t.Error("没连上时「检测连接」是主按钮")
	}

	h.Resp["doctor --probe"] = hiroapi.Result{OK: true, Data: []byte(`{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`)}
	s.Probe(h)
	for i := 0; i < 3; i++ {
		tt.Frame()
	}
	if s.step != 1 || !tt.HasText("重新检测") || tt.HasText("检测连接") || tt.HasText("先跳过") {
		t.Fatalf("已连上：第 %d 步 %q", s.step, tt.Texts())
	}
	if !isPrimary(t, tt, "下一步") || isPrimary(t, tt, "重新检测") {
		t.Error("已连上时「下一步」是主按钮、「重新检测」是次按钮")
	}
}

// isPrimary 看按钮底色是不是实色（主按钮；测试器里没有 App 的主题，强调色是默认蓝，App 里是主题橙），
// 次按钮是白底描边。取字左边 9 个点的按钮底。
func isPrimary(t *testing.T, tt *ui.Tester, label string) bool {
	t.Helper()
	r, ok := tt.Find(label)
	if !ok {
		t.Fatalf("没有 %q：%q", label, tt.Texts())
	}
	img := tt.Image()
	sc := float32(img.Bounds().Dx()) / 1280
	px := color.RGBAModel.Convert(img.At(int((r.X-9)*sc), int((r.Y+r.H/2)*sc))).(color.RGBA)
	hi, lo := max(px.R, px.G, px.B), min(px.R, px.G, px.B)
	return hi-lo > 80
}

// 获取 Key 的地址是链接，点了在浏览器里打开（改后 critique P1：原来只能选中复制）。
func TestWizardKeyURLOpens(t *testing.T) {
	const url = "https://platform.example.com/api_keys"
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	d.Providers = func() []Preset {
		return []Preset{{ID: "deepseek", DefaultModel: "deepseek-chat", KeyURL: url}, {ID: "kimi", DefaultModel: "kimi-k2", KeyURL: "https://platform.example.com/kimi"}}
	}
	s := New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step, s.provider = 3, "deepseek"
	tt.Frame()
	tt.Frame()
	a, ok := tt.AccessByRole(ui.RoleLink, url)
	if !ok {
		t.Fatalf("获取地址要是链接：%q", tt.Texts())
	}
	tt.ClickAt(a.Bounds.X+a.Bounds.W/2, a.Bounds.Y+a.Bounds.H/2)
	tt.Frame()
	if got := tt.OpenedURLs(); len(got) != 1 || got[0] != url {
		t.Errorf("点了要打开申请页：%v", got)
	}
	// 链接选不中：旁边的「复制」把地址放进剪贴板（#271 审查）
	if err := plugintest.ClickButton(tt, "复制获取地址"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if tt.Clipboard() != url || !tt.HasText("已复制") {
		t.Errorf("「复制」要把地址放进剪贴板：%q", tt.Clipboard())
	}
	if an := tt.Announcements(); len(an) == 0 || an[len(an)-1] != "已复制获取地址" {
		t.Errorf("复制后要播报给读屏：%v", an)
	}
	// 换一家服务商：「已复制」复原（#271 复审）
	if err := plugintest.ClickButton(tt, ProviderLabel("kimi")); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if tt.HasText("已复制") {
		t.Errorf("换服务商后不该还写已复制：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, ProviderLabel("deepseek")); err != nil { // 再换回来：也是没复制过的样子
		t.Fatal(err)
	}
	tt.Frame()
	if tt.HasText("已复制") {
		t.Errorf("换回原来的服务商也不该还写已复制：%q", tt.Texts())
	}
}

// 没装游戏数据才出提示块，下一步按能不能装写准；装了不出。
func TestDataMissingCallout(t *testing.T) {
	none := `{"current":{},"latest":{"short":"edc305a"},"update_available":true,"can_update":true,"blocked":null}`
	notChecked := `{"current":{},"latest":{},"update_available":false,"can_update":false,"blocked":null}`
	blocked := `{"current":{},"latest":{"short":"edc305a"},"update_available":true,"can_update":false,"blocked":{"code":"needs_app","message":"要新版初星助手"}}`
	for _, c := range []struct {
		name, check, want string
	}{
		{"能装", none, "点下面的「更新」下载"},
		{"没查到新数据", notChecked, "查到后再点「更新」下载"},
		{"装不了", blocked, "现在这里装不了，原因写在下面"},
		{"装了", dataLatest, ""},
	} {
		tt, _, _ := dataPanel(t, c.check, nil)
		has := tt.HasText("游戏数据还没装")
		if has != (c.want != "") || (c.want != "" && !tt.HasText(c.want)) {
			t.Errorf("%s：提示块 %v，要 %q：%q", c.name, has, c.want, tt.Texts())
		}
	}
}

// 版本与更新：开发构建（没有更新器）、不能自己更新的包，都写清楚为什么不能在这里更新。
func TestUpdateSectionExplainsNoAutoUpdate(t *testing.T) {
	tt, _, _ := dataPanel(t, dataLatest, nil)
	if !tt.HasText("这是本机开发构建：没有发布版本号，也不能在这里自动更新。") {
		t.Errorf("没有更新器：%q", tt.Texts())
	}
	tt, _, _ = dataPanel(t, dataLatest, func(d *Deps) { d.AppUpdate = &fakeUpdater{enabled: false} })
	if !tt.HasText("这个包不能自己更新") {
		t.Errorf("不能自己更新的包：%q", tt.Texts())
	}
}

// 存不上（比如钥匙串写不进）：留在这一步，写出原因。
func TestWizardModelNoKeySaveErrorStays(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	d.Save = func(Settings, string) error { return errors.New("写不进设置文件") }
	s := New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step = 3
	tt.Frame()
	s.provider = "none"
	tt.Frame()
	if err := plugintest.ClickButton(tt, "下一步"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if s.step != 3 || !tt.HasText("写不进设置文件") {
		t.Errorf("存不上要留在这一步并写原因：第 %d 步 %q", s.step, tt.Texts())
	}
}

// 测通以后又改了表单（换模型），「下一步」要把改动存下来再测，不能直接往下走把改动丢掉（#267 复审）。
func TestWizardModelEditAfterTestSavesAgain(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	d.Save = func(st Settings, key string) error { // 和真的一样：存过 Key 就记 HasKey
		if key != "" {
			st.HasKey = true
		}
		f.s = st
		return nil
	}
	s := New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step = 3
	tt.Frame()
	s.provider, s.model, s.key = "deepseek", "deepseek-chat", "sk-test-not-real"
	tt.Frame()
	testedThenBack(t, tt, s) // 向导里没有「测试连接」（N92）：下一步测通进第 4 步，再回到这一步
	if !s.testedOK() || s.step != 3 {
		t.Fatalf("测通后回到模型这一步：%v 第 %d 步", s.testedOK(), s.step)
	}
	s.model = "deepseek-reasoner"
	tt.Frame()
	if err := plugintest.ClickButton(tt, "下一步"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if f.s.Model != "deepseek-reasoner" || s.step != 4 {
		t.Errorf("改过的模型要存下来再往下走：存的 %q，第 %d 步", f.s.Model, s.step)
	}
}

// 侧栏、首页的模型一行：只有 API 类写模型名。
func TestModelLabelOnlyApiHasModel(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "codex", Model: "deepseek-chat", WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	s := New(f.deps())
	p := s.Plugin()
	tt := ui.NewTester(func(c *ui.Context) { ui.Column(c).Children(func() { p.Footer(c, h) }) }, 232, 120)
	tt.Frame()
	if tt.HasText("deepseek-chat") {
		t.Errorf("Codex 不写上一家的模型名：%q", tt.Texts())
	}
	for _, ch := range p.Checks(h) {
		if strings.Contains(ch.Value, "deepseek-chat") {
			t.Errorf("首页的模型一项也不写：%q", ch.Value)
		}
	}
}

// 检查失败时（下面没有「更新」按钮）缺数据提示叫人重试检查（#267 复审 / CodeRabbit）。
func TestDataMissingCalloutWhenCheckFails(t *testing.T) {
	none := `{"current":{},"latest":{"short":"edc305a"},"update_available":true,"can_update":true,"blocked":null}`
	tt, h, _ := dataPanel(t, none, nil)
	h.Resp["data check"] = hiroapi.Result{Error: &hiroapi.CliError{Code: "network", Message: "读不到最新版本"}}
	if err := plugintest.ClickButton(tt, "检查数据更新"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if !tt.HasText("检查没成功，点下面的「检查数据更新」重试") || tt.HasText("点下面的「更新」下载") {
		t.Errorf("检查失败：%q", tt.Texts())
	}
}

// 测通 DeepSeek → 换「不使用模型」存下 → 回上一步再填回同样的 DeepSeek：存着的是「不使用模型」，「下一步」要重新存（CodeRabbit #267）。
func TestWizardModelRetestAfterSavingOther(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	d := f.deps()
	d.Save = func(st Settings, key string) error { // 和真的一样：Key 按服务商记
		if key != "" {
			hk := map[string]bool{}
			for k, v := range st.HasKeys {
				hk[k] = v
			}
			hk[st.Provider] = true
			st.HasKey, st.HasKeys = true, hk
		}
		f.s = st
		return nil
	}
	s := New(d)
	tt := ui.NewTester(func(c *ui.Context) { s.Gate(c, h) }, 1280, 900)
	tt.Frame()
	s.step = 3
	tt.Frame()
	s.provider, s.model, s.key = "deepseek", "deepseek-chat", "sk-test-not-real"
	tt.Frame()
	testedThenBack(t, tt, s)
	s.provider = "none"
	tt.Frame()
	if err := plugintest.ClickButton(tt, "下一步"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.s.Provider != "none" || s.step != 4 {
		t.Fatalf("先存下不使用模型：%q 第 %d 步", f.s.Provider, s.step)
	}
	if err := plugintest.ClickButton(tt, "上一步"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	s.provider, s.model, s.baseURL = "deepseek", "deepseek-chat", ""
	tt.Frame()
	if err := plugintest.ClickButton(tt, "下一步"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if f.s.Provider != "deepseek" || f.s.Model != "deepseek-chat" || s.step != 4 {
		t.Errorf("换回 DeepSeek 要重新存：存的 %q %q，第 %d 步", f.s.Provider, f.s.Model, s.step)
	}
}

// 11-30 critique P1-1：有任务在跑时，侧栏连接那一行照写「已连接」，后面补「任务进行中」（原来整行换掉，看不到游戏还连着没有）。
func TestFooterKeepsGameLineWhileRunning(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", Model: "deepseek-chat", HasKey: true, WizardDone: true}
	h := plugintest.New(map[string]string{"doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`})
	s := New(f.deps())
	p := s.Plugin()
	s.Probe(h)
	h.Live = "j1"
	// 侧栏真实宽度（shell.SidebarWidth 232，减去内边距）：两行各自放得下，不会被截掉（#276 审查）
	tt := ui.NewTester(func(c *ui.Context) { ui.Column(c).Width(200).Children(func() { p.Footer(c, h) }) }, 232, 160)
	tt.Frame()
	for _, want := range []string{"任务进行中", "上次检测：已连接 "} {
		r, ok := tt.Find(want)
		if !ok {
			for _, x := range tt.Texts() {
				if strings.HasPrefix(x, want) {
					r, ok = tt.Find(x)
				}
			}
		}
		if !ok || r.X+r.W > 200.5 {
			t.Errorf("在跑时 %q 要完整显示：%v %q", want, r, tt.Texts())
		}
	}
}

// #276 CodeRabbit：「跑完关游戏」改的是当前连接状态，侧栏在跑时的「上次检测」照旧写真正那次试连的结果和时间。
func TestFooterLastProbeNotOverwrittenByCloseGame(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", Model: "deepseek-chat", HasKey: true, WizardDone: true}
	h := plugintest.New(map[string]string{"doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`})
	h.At = time.Date(2026, 12, 1, 10, 0, 0, 0, time.Local)
	s := New(f.deps())
	p := s.Plugin()
	s.Probe(h)
	// 跑完关游戏那段做的事（closeGameAfter）：当前状态改成已关闭
	off := false
	s.device, s.deviceOK, s.probedAt = "游戏已关闭（点击重连）", &off, h.At.Add(30*time.Minute)
	h.Live = "j2"
	tt := ui.NewTester(func(c *ui.Context) { ui.Column(c).Width(200).Children(func() { p.Footer(c, h) }) }, 232, 160)
	tt.Frame()
	if !tt.HasText("上次检测：已连接 10:00") {
		t.Errorf("上次检测要是真正那次试连：%q", tt.Texts())
	}
}

// testedThenBack：向导模型这一步点「下一步」测通（自己进第 4 步），再点「上一步」回来，表单还是测通的那一份。
func testedThenBack(t *testing.T, tt *ui.Tester, s *S) {
	t.Helper()
	if err := plugintest.ClickButton(tt, "下一步"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if s.step != 4 {
		t.Fatalf("下一步测通应进第 4 步：第 %d 步 %q", s.step, tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "上一步"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
}
