package settings

import (
	"context"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

const (
	dataLatest = `{"current":{"commit":"edc305aac3ac0204806c96164ce36fb795ba81e1","short":"edc305a","committed_at":"2026-11-16T15:04:58Z","updatable":true},` +
		`"latest":{"commit":"edc305aac3ac0204806c96164ce36fb795ba81e1","short":"edc305a"},"update_available":false,"can_update":false,"blocked":null}`
	dataNew = `{"current":{"commit":"d31baf6608ee4553091f28446f628cd3ad66ff01","short":"d31baf6","committed_at":"2026-11-06T02:05:00Z","updatable":true},` +
		`"latest":{"commit":"edc305aac3ac0204806c96164ce36fb795ba81e1","short":"edc305a","committed_at":"2026-11-16T15:04:58Z"},` +
		`"plan":{"mode":"tables","download_bytes":5416584,"changed_count":153,"total_tables":279},"update_available":true,"can_update":true,"blocked":null}`
	dataNeedsApp = `{"current":{"short":"d31baf6"},"latest":{"short":"edc305a"},"plan":{"mode":"tables","download_bytes":1048576,"changed_count":3},` +
		`"update_available":true,"can_update":false,"blocked":{"code":"needs_app","message":"这次游戏数据要新版初星助手：到设置 →「版本与更新」先更新程序","hint":"要求 >=0.1.1-rc.15，本机是 0.1.1-rc.14"}}`
)

// dataPanel 打开设置 → 运行环境，返回画面和假宿主。
func dataPanel(t *testing.T, check string, d func(*Deps)) (*ui.Tester, *plugintest.Host, *S) {
	t.Helper()
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	deps := f.deps()
	if d != nil {
		d(&deps)
	}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "data check": check})
	s := New(deps)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 640, 2400)
	tt.Frame()
	tt.Frame()
	return tt, h, s
}

func disabled(t *testing.T, tt *ui.Tester, name string) bool {
	t.Helper()
	a, ok := tt.AccessByRole(ui.RoleButton, name)
	if !ok {
		t.Fatalf("没有按钮 %q：%q", name, tt.Texts())
	}
	return a.Disabled
}

func TestDataBlockUpToDate(t *testing.T) {
	tt, h, _ := dataPanel(t, dataLatest, nil)
	if !tt.HasText("游戏数据：edc305a（2026-11-16）") || disabled(t, tt, "检查数据更新") {
		t.Fatalf("平时：一行版本 +「检查更新」：%q", tt.Texts())
	}
	if _, ok := tt.AccessByRole(ui.RoleButton, "更新"); ok || tt.HasText("有新数据") {
		t.Errorf("已是最新时不给「更新」：%q", tt.Texts())
	}
	if !h.Called("data check") {
		t.Error("打开运行环境页时要查一次")
	}
}

func TestDataBlockNewVersionAndUpdate(t *testing.T) {
	var gotLines int
	tt, h, s := dataPanel(t, dataNew, func(d *Deps) {
		d.DataUpdate = func(_ context.Context, onLine func(string)) hiroapi.Result {
			onLine(`{"event":"progress","stage":"download","text":"下载 3/153 张表"}`)
			onLine(`{"event":"progress","stage":"game_db","text":"重建主数据库"}`)
			onLine(`{"ok":true,"data":{}}`) // 信封那行不当进度
			gotLines++
			return hiroapi.Result{OK: true, Data: []byte(`{"updated":true,"short":"edc305a","to":"edc305aac3ac0204806c96164ce36fb795ba81e1"}`)}
		}
	})
	if !tt.HasText("有新数据：edc305a（2026-11-16） · 改了 153 张表，约 5.2 MB") || disabled(t, tt, "更新") {
		t.Fatalf("有新版本：写变了几张表、多大，主按钮「更新」：%q", tt.Texts())
	}
	h.Resp["data check"] = hiroapi.Result{OK: true, Data: []byte(dataLatest)}
	if err := plugintest.ClickButton(tt, "更新"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if gotLines != 1 || !tt.HasText("已更新到 edc305a") || tt.HasText("有新数据") {
		t.Errorf("完成：写已更新到哪一版，再查一次：%d %q", gotLines, tt.Texts())
	}
	if len(s.data.lines) != 2 || s.data.lines[0] != "下载 3/153 张表" {
		t.Errorf("进度行：%q", s.data.lines)
	}
}

func TestDataBlockUpdating(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "data check": dataNew})
	var queued []func() func()
	hh := &deferHost{Host: h, q: &queued}
	run := func() {
		for len(queued) > 0 {
			w := queued[0]
			queued = queued[1:]
			if a := w(); a != nil {
				a()
			}
		}
	}
	deps := f.deps()
	deps.DataUpdate = func(_ context.Context, onLine func(string)) hiroapi.Result {
		onLine(`{"event":"progress","stage":"download","text":"下载 12/153 张表"}`)
		return hiroapi.Result{OK: true, Data: []byte(`{"updated":true,"short":"edc305a"}`)}
	}
	s := New(deps)
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, hh, "env") }), 640, 2400)
	for i := 0; i < 3; i++ { // 环境状态、游戏数据检查都在后台：画一帧、跑一轮
		tt.Frame()
		run()
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, "更新"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	if !tt.HasText("准备更新…") || !disabled(t, tt, "更新中…") || !disabled(t, tt, "检查数据更新") {
		t.Fatalf("更新中：按钮禁用：%q", tt.Texts())
	}
	work := queued[0]
	queued = queued[1:]
	finish := work() // 后台跑完了，结果先不交回界面：进度行先进来
	run()
	tt.Frame()
	if !tt.HasText("下载 12/153 张表") || !disabled(t, tt, "更新中…") {
		t.Errorf("更新中：显示进度：%q", tt.Texts())
	}
	h.Resp["data check"] = hiroapi.Result{OK: true, Data: []byte(dataLatest)}
	finish()
	run()
	tt.Frame()
	if !tt.HasText("已更新到 edc305a") {
		t.Errorf("完成：%q", tt.Texts())
	}
}

func TestDataBlockDisabledWhileJobRunning(t *testing.T) {
	updated := 0
	tt, h, _ := dataPanel(t, dataNew, func(d *Deps) {
		d.DataUpdate = func(context.Context, func(string)) hiroapi.Result {
			updated++
			return hiroapi.Result{OK: true, Data: []byte(`{"updated":true}`)}
		}
	})
	for _, set := range []func(bool){func(on bool) { h.Live = map[bool]string{true: "job-1"}[on] }, func(on bool) { h.Pending_ = on }} {
		set(true)
		tt.Frame()
		if !disabled(t, tt, "更新") || !tt.HasText("正在打局，打完再更新") {
			t.Fatalf("打局中：「更新」禁用，写原因：%q", tt.Texts())
		}
		_ = plugintest.ClickButton(tt, "更新")
		tt.Frame()
		if updated != 0 {
			t.Fatal("打局中不能更新")
		}
		set(false)
	}
}

func TestDataBlockNeedsNewApp(t *testing.T) {
	tt, _, _ := dataPanel(t, dataNeedsApp, nil)
	if !tt.HasText("这次游戏数据要新版初星助手：到设置 →「版本与更新」先更新程序") {
		t.Fatalf("要新程序：写原因：%q", tt.Texts())
	}
	if _, ok := tt.AccessByRole(ui.RoleButton, "更新"); ok {
		t.Errorf("要新程序时不给「更新」：%q", tt.Texts())
	}
}

func TestDataBlockUpdateFails(t *testing.T) {
	tt, _, _ := dataPanel(t, dataNew, func(d *Deps) {
		d.DataUpdate = func(context.Context, func(string)) hiroapi.Result {
			return hiroapi.Result{Exit: 1, Error: &hiroapi.CliError{Code: "download", Message: "t.IdolCard.jsonl.gz：内容哈希不对", Hint: "检查网络后重试"}}
		}
	})
	if err := plugintest.ClickButton(tt, "更新"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if !tt.HasText("更新失败：t.IdolCard.jsonl.gz：内容哈希不对（检查网络后重试）") || !tt.HasText("当前游戏数据照常可用，可稍后重试。") {
		t.Errorf("失败：写原因，当前数据照常可用：%q", tt.Texts())
	}
	if disabled(t, tt, "更新") {
		t.Error("失败后可以再点")
	}
}

func TestDataBlockCheckFails(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`})
	h.Resp["data check"] = hiroapi.Result{Error: &hiroapi.CliError{Code: "network", Message: "读不到最新版本", Hint: "检查网络后重试"}}
	s := New(f.deps())
	p := s.Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 640, 2400)
	tt.Frame()
	tt.Frame()
	if !tt.HasText("检查失败：读不到最新版本（检查网络后重试）") || !tt.HasText("游戏数据：读取中…") {
		t.Errorf("检查失败：%q", tt.Texts())
	}
}

// 启动后在后台查一次（--cached，一天最多真查一次）；有新数据时侧栏底部提示一行，点了打开运行环境页。
func TestDataStartupCheckAndFooterHint(t *testing.T) {
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", Model: "deepseek-chat", HasKey: true, WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[]}`, "data check": dataNew})
	s := New(f.deps())
	p := s.Plugin()
	tt := ui.NewTester(func(c *ui.Context) {
		if !s.Gate(c, h) {
			ui.Column(c).Children(func() { p.Footer(c, h) })
		}
	}, 232, 200)
	tt.Frame()
	tt.Frame()
	n := 0
	for _, c := range h.Calls {
		if strings.Join(c, " ") == "data check --cached" {
			n++
		}
	}
	if n != 1 {
		t.Fatalf("启动后查一次（--cached）：%v", h.Calls)
	}
	if !tt.HasText("有新的游戏数据") {
		t.Fatalf("侧栏底部提示：%q", tt.Texts())
	}
	if err := tt.Click("有新的游戏数据"); err != nil {
		t.Fatal(err)
	}
	if h.Panel != [2]string{"settings", "env"} {
		t.Errorf("点了打开运行环境页：%v", h.Panel)
	}
	tt.Frame()
	n = 0
	for _, c := range h.Calls {
		if c[0] == "data" {
			n++
		}
	}
	if n != 1 {
		t.Errorf("只查一次，不自动下载：%v", h.Calls)
	}
}

// 新数据要新程序（或开发环境）时更新不了：侧栏底部不提示；打局中挡住的照样提示（打完就能更新）。
func TestDataFooterHiddenWhenBlocked(t *testing.T) {
	dataJobRunning := strings.Replace(dataNew, `"can_update":true,"blocked":null`,
		`"can_update":false,"blocked":{"code":"job_running","message":"正在打局，打完再更新"}`, 1)
	dataDev := strings.Replace(dataNew, `"can_update":true,"blocked":null`,
		`"can_update":false,"blocked":{"code":"dev_mode","message":"开发环境的主数据跟着代码钉的版本走，不在这里更新"}`, 1)
	for _, tc := range []struct {
		name, check string
		want        bool
	}{
		{"needs_app", dataNeedsApp, false},
		{"dev_mode", dataDev, false},
		{"job_running", dataJobRunning, true},
		{"can_update", dataNew, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := &fake{secrets: map[string]string{}, ready: true}
			f.s = Settings{Provider: "deepseek", Model: "deepseek-chat", HasKey: true, WizardDone: true}
			h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "doctor --probe": `{"items":[]}`, "data check": tc.check})
			s := New(f.deps())
			p := s.Plugin()
			tt := ui.NewTester(func(c *ui.Context) {
				if !s.Gate(c, h) {
					ui.Column(c).Children(func() { p.Footer(c, h) })
				}
			}, 232, 200)
			tt.Frame()
			tt.Frame()
			if got := tt.HasText("有新的游戏数据"); got != tc.want {
				t.Errorf("侧栏底部提示 = %v，要 %v：%q", got, tc.want, tt.Texts())
			}
		})
	}
}

// deferPanel 打开运行环境页，后台任务排队、由 run 手动跑（看「在途」时的界面）。
func deferPanel(t *testing.T, d func(*Deps)) (*ui.Tester, *plugintest.Host, *[]func() func(), func()) {
	t.Helper()
	f := &fake{secrets: map[string]string{}, ready: true}
	f.s = Settings{Provider: "deepseek", WizardDone: true}
	h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "data check": dataNew})
	var queued []func() func()
	hh := &deferHost{Host: h, q: &queued}
	run := func() {
		for len(queued) > 0 {
			w := queued[0]
			queued = queued[1:]
			if a := w(); a != nil {
				a()
			}
		}
	}
	deps := f.deps()
	if d != nil {
		d(&deps)
	}
	p := New(deps).Plugin()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, hh, "env") }), 640, 2600)
	for i := 0; i < 3; i++ {
		tt.Frame()
		run()
	}
	tt.Frame()
	return tt, h, &queued, run
}

// #230 评审 ⑦：「检查更新」在途时「更新」不能点，查完才能点。
func TestDataUpdateDisabledWhileChecking(t *testing.T) {
	updated := 0
	tt, _, queued, run := deferPanel(t, func(d *Deps) {
		d.DataUpdate = func(context.Context, func(string)) hiroapi.Result {
			updated++
			return hiroapi.Result{OK: true, Data: []byte(`{"updated":true,"short":"edc305a"}`)}
		}
	})
	if disabled(t, tt, "更新") {
		t.Fatalf("查完有新数据：「更新」能点：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "检查数据更新"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if len(*queued) == 0 || !disabled(t, tt, "更新") || !disabled(t, tt, "检查中…") {
		t.Fatalf("检查在途：「更新」禁用：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "更新")
	tt.Frame()
	if updated != 0 || len(*queued) != 1 {
		t.Fatalf("检查在途时点「更新」不该开始更新：updated=%d queued=%d", updated, len(*queued))
	}
	run()
	tt.Frame()
	if disabled(t, tt, "更新") {
		t.Errorf("查完后「更新」又能点：%q", tt.Texts())
	}
}

// #230 评审 ③：游戏数据更新中，「更新运行环境」不能点，写原因；更新完恢复。
func TestUpgradeEnvDisabledWhileDataUpdating(t *testing.T) {
	upgraded := 0
	behind := "程序还是 0.1.1-rc.9 版，界面已经是 0.1.1 版"
	tt, _, _, run := deferPanel(t, func(d *Deps) {
		d.BootStatus = func(context.Context) BootStatus { return BootStatus{Ready: true, Behind: behind} }
		d.BootUpgrade = func(context.Context, func(string)) error { upgraded++; return nil }
		d.DataUpdate = func(context.Context, func(string)) hiroapi.Result {
			return hiroapi.Result{OK: true, Data: []byte(`{"updated":true,"short":"edc305a"}`)}
		}
	})
	if !tt.HasText(behind) || disabled(t, tt, "更新运行环境") {
		t.Fatalf("平时「更新运行环境」能点：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "更新"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !disabled(t, tt, "更新中…") || !disabled(t, tt, "更新运行环境") || !tt.HasText("游戏数据正在更新，完成后再更新运行环境。") {
		t.Fatalf("游戏数据更新中：「更新运行环境」禁用、写原因：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "更新运行环境")
	tt.Frame()
	if upgraded != 0 {
		t.Fatal("游戏数据更新中不能更新运行环境")
	}
	if !tt.HasText("重装运行环境") || !disabled(t, tt, "重装运行环境") {
		t.Fatal("游戏数据更新中「重装运行环境」也要禁用")
	}
	run()
	tt.Frame()
	if !tt.HasText("重装运行环境") || disabled(t, tt, "重装运行环境") {
		t.Errorf("游戏数据更新完：「重装运行环境」恢复")
	}
	if disabled(t, tt, "更新运行环境") || tt.HasText("游戏数据正在更新，完成后再更新运行环境。") {
		t.Errorf("游戏数据更新完：「更新运行环境」恢复：%q", tt.Texts())
	}
}
