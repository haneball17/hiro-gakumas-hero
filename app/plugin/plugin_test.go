package plugin

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"
)

func reg() *Registry {
	r := &Registry{}
	r.Add(&Plugin{ID: "start", Name: "开局", Tools: []string{"run start"},
		Commands: []Command{{Name: "开局", Hint: "开一局"}},
		Cards:    map[string]CardView{"confirm": func(*ui.Context, Host, Card) {}}})
	r.Add(&Plugin{ID: "library", Name: "资料库", Tools: []string{"info idols", "catalog search"},
		Commands: []Command{{Name: "资料库"}, {Name: "扫描"}},
		Cards:    map[string]CardView{"info": func(*ui.Context, Host, Card) {}}})
	return r
}

func TestRegistryFindsCardOwner(t *testing.T) {
	p, v := reg().CardView("info")
	if p == nil || p.ID != "library" || v == nil {
		t.Fatalf("info 卡归 %v", p)
	}
	if p, _ := reg().CardView("nobody"); p != nil {
		t.Errorf("没人认领的卡不该有主人：%v", p.ID)
	}
}

func TestCommandsMatchPrefix(t *testing.T) {
	got := reg().Commands("开")
	if len(got) != 1 || got[0].Command.Name != "开局" || got[0].Plugin.ID != "start" {
		t.Fatalf("开 → %+v", got)
	}
	if all := reg().Commands(""); len(all) != 3 {
		t.Errorf("空前缀列出全部，得到 %d 条", len(all))
	}
}

func TestToolOwner(t *testing.T) {
	r := reg()
	if r.ToolOwner("info idols") != "library" || r.ToolOwner("doctor") != "" {
		t.Error("工具认领不对")
	}
}

type nopHost struct{ Host }

func TestGatherSkipsSlowAndTruncates(t *testing.T) {
	r := &Registry{}
	r.Add(&Plugin{ID: "a", Name: "账号", Context: func(context.Context, Host) string { return "PLv 52" }})
	r.Add(&Plugin{ID: "slow", Name: "慢", Context: func(ctx context.Context, _ Host) string {
		<-ctx.Done()
		return "来不及"
	}})
	r.Add(&Plugin{ID: "empty", Name: "空", Context: func(context.Context, Host) string { return "" }})
	r.Add(&Plugin{ID: "long", Name: "长", Context: func(context.Context, Host) string { return strings.Repeat("字", 3000) }})
	now := time.Date(2026, 11, 24, 1, 30, 0, 0, time.Local)
	out := Gather(context.Background(), r, nopHost{}, now, 50*time.Millisecond)
	if !strings.HasPrefix(out, "## 现在的情况（11-24 01:30）") {
		t.Errorf("开头：%q", out[:min(60, len(out))])
	}
	if !strings.Contains(out, "### 账号\nPLv 52") {
		t.Error("没有账号")
	}
	if strings.Contains(out, "来不及") || strings.Contains(out, "### 慢") || strings.Contains(out, "### 空") {
		t.Error("慢的、空的不该出现")
	}
	if n := strings.Count(out, "字"); n != MaxContextRunes {
		t.Errorf("长文本截到 %d 字，要 %d", n, MaxContextRunes)
	}
	if strings.Index(out, "### 账号") > strings.Index(out, "### 长") {
		t.Error("按注册顺序")
	}
}

func TestGatherEmptyWhenNothing(t *testing.T) {
	if out := Gather(context.Background(), &Registry{}, nopHost{}, time.Now(), time.Second); out != "" {
		t.Errorf("没有上下文时返回空串，得到 %q", out)
	}
}

func TestFailReason(t *testing.T) {
	v := &JobView{State: "failed", Job: &Job{}, Events: []JobEvent{
		{Type: "log", Text: "[2026-11-23 12:42:18,555] [ERROR] [hiro.runtime.loop] 判页抛了异常"},
		{Type: "log", Text: "停下：点了 s_card-3-0027 但列表里没显示为选中（截图在 reports/live/calib/x）"},
		{Type: "failed", Text: "任务出错退出（代码 1），看上面的日志"},
	}}
	if r := v.FailReason(); r != "点了 s_card-3-0027 但列表里没显示为选中" {
		t.Errorf("从日志找原因：%q", r)
	}
	v.Events = append(v.Events, JobEvent{Type: "failed", Reason: "事件里的原因"})
	if r := v.FailReason(); r != "事件里的原因" {
		t.Errorf("failed 事件带的原因：%q", r)
	}
	v.Job.Reason = "任务上的原因"
	if r := v.FailReason(); r != "任务上的原因" {
		t.Errorf("任务上的原因：%q", r)
	}
	if r := (&JobView{State: "done"}).FailReason(); r != "" {
		t.Errorf("没出错不该有原因：%q", r)
	}
}

func TestDegradedLines(t *testing.T) {
	var none *JobView
	if got := none.DegradedLines(); got != nil {
		t.Errorf("空任务：%q", got)
	}
	v := &JobView{State: "done", Job: &Job{Degraded: []Degraded{
		{What: "出牌搜索", Fallback: "uinet", Count: 9,
			Why:   map[string]int{"TowerGnrpa 开局失败：不知道这一层的考试设置": 6, "搜索出错": 2, "跟踪丢了": 1},
			Where: []string{"tower-3", "tower-4", "tower-5", "tower-6", "tower-7"}},
		{What: "画面识别", Fallback: "LLM 兜底", Count: 1, Why: map[string]int{"认不出 PRESENT": 1}},
		{What: "租借勾「プラン適正」", Count: 2},
		{What: "画面识别", Count: 30, Where: []string{"a", "b", "c", "d", "e"}, WhereN: 30}, // CLI 只存前 20 处，WhereN 是一共几处
		// CLI 把种类太多的原因并成「其他 N 种原因」：次数再多也排最后，不挤掉真正的原因（复审 2 #2）
		{What: "出牌搜索", Count: 33, Why: map[string]int{"其他 23 种原因": 23, "手牌对不上 #0": 2, "手牌对不上 #1": 1}},
	}}}
	got := v.DegradedLines()
	want := []string{
		"出牌搜索没用上 9 次，改用 uinet：TowerGnrpa 开局失败：不知道这一层的考试设置（6 次）；搜索出错（2 次）等（tower-3、tower-4、tower-5、tower-6 等 5 处）",
		"画面识别没用上 1 次，改用 LLM 兜底：认不出 PRESENT",
		"租借勾「プラン適正」没用上 2 次",
		"画面识别没用上 30 次（a、b、c、d 等 30 处）",
		"出牌搜索没用上 33 次：手牌对不上 #0（2 次）；手牌对不上 #1（1 次）等",
	}
	if strings.Join(got, "\n") != strings.Join(want, "\n") {
		t.Errorf("降级行：\n%s\n想要：\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
}

// N70：库存提示（Last）排在各插件的准备状态最后，哪怕报它的插件注册得早：首页那一行「游戏」仍是第一项，
// 第一次用的清单里主按钮仍给「检测连接」。其余照注册顺序。
func TestChecksPutLastAtEnd(t *testing.T) {
	r := &Registry{}
	r.Add(&Plugin{ID: "library", Checks: func(Host) []Check { return []Check{{Name: "库存", Option: true, Last: true}} }})
	r.Add(&Plugin{ID: "settings", Checks: func(Host) []Check { return []Check{{Name: "游戏"}, {Name: "AI 模型", Option: true}} }})
	var names []string
	for _, ch := range r.Checks(nil) {
		names = append(names, ch.Name)
	}
	if strings.Join(names, ",") != "游戏,AI 模型,库存" {
		t.Errorf("准备状态顺序：%v", names)
	}
}
