package plan

import (
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func quietHost(t *testing.T, plan string) *plugintest.Host {
	common.Shared.Reset() // 卡名缓存是全局的：别让这里查过的编号影响别的测试
	t.Cleanup(common.Shared.Reset)
	return plugintest.New(map[string]string{"plan show": plan, "catalog lookup": `{"items":{}}`, "catalog sprite": `{"path":""}`, "info formations": `{"items":[]}`})
}

// 12-03 CodeRabbit：回忆「缺」的简报不断言玩家没有（库存扫描可能漏），只说库存里没扫到，并留重扫入口。
func TestMissingMemoryBriefSaysNotScanned(t *testing.T) {
	h := quietHost(t, memRateJSON)
	tt := ui.NewTester(panelOf(newState(), h), 900, 2000)
	tt.Frame()
	tt.Frame()
	if !hasSub(tt, "库存里没扫到") || hasSub(tt, "你还没有") {
		t.Errorf("简报要说库存里没扫到、不说你没有：%q", tt.Texts())
	}
	if _, ok := tt.AccessByRole(ui.RoleButton, "重新扫描回忆"); !ok {
		t.Error("要留重扫入口")
	}
}

// 12-03 CodeRabbit：编成名提示要列出 CheckName 实际接受的字符，并说明只在支持的平台改名、Mac 跳过。
func TestNameNoteListsAcceptedChars(t *testing.T) {
	tt := ui.NewTester(panelOf(newState(), quietHost(t, planJSON)), 900, 2000)
	tt.Frame()
	tt.Frame()
	for _, s := range []string{"句点", "下划线", "连字符", "Mac", "填 off 不改名", "14"} {
		if !hasSub(tt, s) {
			t.Errorf("编成名提示缺 %q：%q", s, tt.Texts())
		}
	}
}

// 12-03 CodeRabbit：改号失败要保留 CLI 的错误正文，有 Hint 一并给人看；不发起写入。
func TestSetSlotsErrorKeepsHint(t *testing.T) {
	h := quietHost(t, planJSON)
	h.Resp["plan set-slots"] = hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "wrong_mode", Message: "当前方案是 hif 的", Hint: "先切到 hif 再写"}}
	s := newState()
	tt := ui.NewTester(panelOf(s, h), 900, 2000)
	tt.Frame()
	tt.Frame()
	s.supPick = s.slotLabel("hajime", "support", 5)
	tt.Frame()
	if err := plugintest.ClickButton(tt, "写入游戏"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if !hasSub(tt, "没改成方案的编成号：当前方案是 hif 的") || !hasSub(tt, "先切到 hif 再写") {
		t.Errorf("要带上正文和 hint：%q", tt.Texts())
	}
	if len(h.RunArgs_) != 0 {
		t.Errorf("改号失败不能写：%v", h.RunArgs_)
	}
}

// 12-03 CodeRabbit：租借卡也写属性文字，属性为空时不显示。
func TestRentalShowsAttrText(t *testing.T) {
	withAttr := strings.Replace(planJSON, `"name":"光に向かって","attr":"Vo"`, `"name":"光に向かって","attr":"Vi"`, 1)
	tt := ui.NewTester(panelOf(newState(), quietHost(t, withAttr)), 900, 2000)
	tt.Frame()
	tt.Frame()
	if !tt.HasText("视觉") {
		t.Errorf("租借卡（Vi）要写属性文字：%q", tt.Texts())
	}
	noAttr := strings.Replace(planJSON, `"name":"光に向かって","attr":"Vo"`, `"name":"光に向かって","attr":""`, 1)
	tt2 := ui.NewTester(panelOf(newState(), quietHost(t, noAttr)), 900, 2000)
	tt2.Frame()
	tt2.Frame()
	if tt2.HasText("视觉") || !tt2.HasText("租借") {
		t.Errorf("属性为空不显示属性：%q", tt2.Texts())
	}
}

// 12-03 CodeRabbit：「怎么选的」要写明先按可达等级折算、再排序、SP 不足时换掉排名靠后的。
func TestHowNoteMentionsLevelDiscount(t *testing.T) {
	tt := ui.NewTester(panelOf(newState(), quietHost(t, rateJSON)), 900, 2000)
	tt.Frame()
	tt.Frame()
	if err := plugintest.ClickButton(tt, "怎么选的"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !hasSub(tt, "折算") || !hasSub(tt, "排名靠后") {
		t.Errorf("怎么选的要写折算和换卡：%q", tt.Texts())
	}
}

// 12-03 CodeRabbit：游戏里改过名的号，提示走改名分支，不先匹配「这张偶像卡之前写的」。
func TestRenamedSlotNoteBeforeIdolMatch(t *testing.T) {
	h := quietHost(t, planJSON)
	h.Resp["plan slots"] = okRes(`{"mode":"hajime","support":[{"set":2,"state":"renamed","game_name":"Mine","idol_card_id":"i_card-skin-ttmr-3-0012","idol_name":"月村手毬","filled":5}],"memory":[]}`)
	s := newState()
	tt := ui.NewTester(panelOf(s, h), 900, 2000)
	for i := 0; i < 3; i++ {
		tt.Frame()
	}
	if !hasSub(tt, "游戏里改过名的编成「Mine」") || hasSub(tt, "是这张偶像卡之前写的") {
		t.Errorf("renamed 要走改名提示：%q", tt.Texts())
	}
}

// 12-03 CodeRabbit：后台生成方案期间「写入游戏」不可用。
func TestWriteDisabledWhileGenerating(t *testing.T) {
	h := quietHost(t, planJSON)
	s := newState()
	tt := ui.NewTester(panelOf(s, h), 900, 2000)
	tt.Frame()
	tt.Frame()
	s.busy = true
	tt.Frame()
	_ = plugintest.ClickButton(tt, "写入游戏")
	tt.Frame()
	if len(h.RunArgs_) != 0 {
		t.Fatalf("生成中不能写：%v", h.RunArgs_)
	}
	s.busy = false
	tt.Frame()
	if err := plugintest.ClickButton(tt, "写入游戏"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 {
		t.Errorf("生成完能写：%v", h.RunArgs_)
	}
}

// 12-03 CodeRabbit：读取进行中又有人要重读（任务结束）：先记下，这次读完再读一次，最终显示最新状态。
func TestLoadWhileLoadingRereads(t *testing.T) {
	h := quietHost(t, planJSON)
	h.Hold = true
	s := newState()
	s.load(h)
	s.load(h) // 读取还没回来，被跳过：要记待重读
	h.Resp["plan show"] = okRes(strings.Replace(planJSON, "2026-11-23 20:00", "2026-11-24 09:00", 1))
	h.Release()
	if got := len(calls(h, "plan show")); got != 2 {
		t.Fatalf("读完要再读一次：读了 %d 次", got)
	}
	if s.plan == nil || s.plan.Created != "2026-11-24 09:00" {
		t.Errorf("最终要是最新的方案：%+v", s.plan)
	}
	s.load(h)
	if got := len(calls(h, "plan show")); got != 3 {
		t.Errorf("没有待重读时只读一次：%d", got)
	}
}

// 12-03 CodeRabbit：任何非 scan-idols 的任务结束都让编成位和登记缓存失效（没有方案、方案没读到时也一样）。
func TestJobEndInvalidatesSlotCaches(t *testing.T) {
	for _, kind := range []string{"write-formation", "scan-formations", "new", "scan-memories"} {
		h := quietHost(t, planJSON)
		s := newState()
		s.slotsLoaded = true
		s.reg["hajime"] = &regSlots{}
		s.regErr["hajime"] = "x"
		s.regLoading["hajime"] = true
		gen := s.regGen
		s.onJobEnd(h, &plugin.JobView{Job: &plugin.Job{Kind: kind}})
		if s.slotsLoaded || len(s.reg) != 0 || len(s.regErr) != 0 || len(s.regLoading) != 0 || s.regGen != gen+1 {
			t.Errorf("%s 结束没让缓存失效：%+v", kind, s)
		}
	}
	h := quietHost(t, planJSON)
	s := newState()
	s.slotsLoaded = true
	s.onJobEnd(h, &plugin.JobView{Job: &plugin.Job{Kind: "scan-idols"}})
	if !s.slotsLoaded {
		t.Error("scan-idols 不动编成位缓存")
	}
}
