package start

import (
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 12-10 用户：勾「接着游戏里正在进行的培育」时偶像卡选择被藏起来、不发 --idol，后端沿用上一局 trace 的偶像（12-09 千奈的局被当成广打）。
// 接着打也要选偶像卡，没选不能开始；选了就带 --idol。
func TestResumeAsksForIdol(t *testing.T) {
	for _, kind := range []string{"hif", "hajime", "nia"} {
		s := &state{mode: modeIndex(kind), resume: true}
		if !s.needIdol() {
			t.Errorf("%s 接着打：要显示偶像卡选择", kind)
		}
		if a, why := s.args(); a != nil || why != "" {
			t.Errorf("%s 接着打没选偶像卡：不能开始，%v %q", kind, a, why)
		}
		s.pick.Chosen = idol{ID: "i_card-skin-kcna-3-019", Name: "【ガラクタロード】倉本千奈"}
		a, label := s.args()
		got := strings.Join(a, " ")
		if !strings.Contains(got, "--command resume") || !strings.Contains(got, "--idol i_card-skin-kcna-3-019") {
			t.Errorf("%s 接着打要带偶像卡：%q", kind, got)
		}
		if strings.Contains(got, "--difficulty") || strings.Contains(got, "--boost") || strings.Contains(got, "--event") {
			t.Errorf("%s 接着打不带开局才用的参数：%q", kind, got)
		}
		if !strings.Contains(label, "倉本千奈") {
			t.Errorf("%s 接着打的说明要写偶像：%q", kind, label)
		}
	}
}

// 首页「开始培育」弹窗的「接着打」：不直接开（不知道偶像），带上模式、勾好接着打，去开局页选偶像卡。
func TestResumeChipGoesToStartPage(t *testing.T) {
	h := plugintest.New(map[string]string{"run status": `{"recent":[{"id":"c","kind":"nia","started_at":200}]}`})
	h.HomeDir = t.TempDir()
	p := New()
	for _, ch := range p.Chips {
		if ch.Label == "开始培育" {
			ch.Run(h)
		}
	}
	tt := ui.NewTester(func(c *ui.Context) { p.Overlay(c, h) }, 900, 900)
	tt.Frame()
	pickAndStart(t, tt, "接着游戏里正在进行的培育", "去选偶像卡")
	if len(h.RunArgs_) != 0 {
		t.Fatalf("接着打不能不选偶像就开：%v", h.RunArgs_)
	}
	if h.Panel[0] != "start" {
		t.Fatalf("要去开局页：%v", h.Panel)
	}
	pt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, ""); p.ActionBar(c, h, "") }, 900, 1400)
	pt.Frame()
	if !pt.HasText("先选一张偶像卡") || !pt.HasText("PRO / MASTER，遇到未知页面自动暂停接管。") {
		t.Errorf("开局页要等选偶像卡：%q", pt.Texts())
	}
}

// 12-10 审查：会话里之前选过别的偶像 / 开过刷回忆 / 开局页停在本战时，弹窗「接着打」去开局页不能预填，阶段按最近一局 H.I.F。
func TestResumeChipClearsStaleChoices(t *testing.T) {
	h := plugintest.New(map[string]string{"run status": `{"recent":[{"id":"a","kind":"hif","started_at":100,"params":{"mode":"qualify"}}]}`})
	h.HomeDir = t.TempDir()
	s := &state{mode: modeIndex("hajime"), farm: true, hifMain: 1}
	s.pick.Chosen = idol{ID: "i_card-skin-shro-3-007", Name: "篠澤広"}
	s.openProduce(h)
	tt := ui.NewTester(func(c *ui.Context) { s.produceDialog(c, h) }, 900, 900)
	tt.Frame()
	pickAndStart(t, tt, "接着游戏里正在进行的培育", "去选偶像卡")
	if s.pick.Chosen.ID != "" || s.farm || s.hifMain != 0 || modes[s.mode].id != "hif" || !s.resume {
		t.Errorf("要清掉旧选择：%+v farm=%v hifMain=%d mode=%s", s.pick.Chosen, s.farm, s.hifMain, modes[s.mode].id)
	}
	if a, _ := s.args(); a != nil {
		t.Errorf("没重新选偶像卡不能开始：%v", a)
	}
	// 再从「选别的偶像」进开局页：是新开一局，接着打复位
	h.Panel = [2]string{}
	s.produceOpen, s.produceKey = true, ""
	tt.Frame()
	pickAndStart(t, tt, "选别的偶像", "去开局页")
	if s.resume || h.Panel[0] != "start" {
		t.Errorf("选别的偶像要复位接着打：resume=%v %v", s.resume, h.Panel)
	}
}

// lastHIFMode：按最近一局 H.I.F 的阶段（12-10 复审）；没写阶段当选拔，别的模式不算。
func TestLastHIFMode(t *testing.T) {
	recent := []plugin.Job{
		{Kind: "hif", StartedAt: 100, Params: map[string]any{"mode": "qualify"}},
		{Kind: "hif", StartedAt: 300, Params: map[string]any{"mode": "main"}},
		{Kind: "nia", StartedAt: 400},
		{Kind: "hif", StartedAt: 200},
	}
	if got := lastHIFMode(recent); got != "main" {
		t.Errorf("最近一局是本战：%q", got)
	}
	if got := lastHIFMode(recent[3:]); got != "qualify" {
		t.Errorf("没写阶段当选拔：%q", got)
	}
	if got := lastHIFMode(recent[2:3]); got != "" {
		t.Errorf("没有 H.I.F：%q", got)
	}
}
