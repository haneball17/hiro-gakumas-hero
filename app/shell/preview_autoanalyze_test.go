package shell

import (
	"context"
	"image/png"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 设了 HIRO_PREVIEW_OUT 才画：任务出错后的自动分析（界面验收用，PNG 不进仓库）
//   - analysis-toast：页面按钮开的任务出错，提示条「看 AI 分析」
//   - analysis-pending：分析还没回来时点进去，先显示「正在分析」
//   - analysis-thread：点了以后看到的「出错分析 · 任务名」对话，修复卡停在等玩家点
//   - analysis-fallback：没配模型，原对话里贴的固定修复建议
func TestPreviewAutoAnalysis(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	save := func(tt *ui.Tester, name string) {
		_ = os.MkdirAll(out, 0o755)
		w, err := os.Create(filepath.Join(out, name+".png"))
		if err != nil {
			t.Fatal(err)
		}
		defer w.Close()
		_ = png.Encode(w, tt.Image())
	}

	call := liveCall("running")
	call.resp["job advise j7"] = advise()
	pend := map[string]any{"id": "p9", "command": "hiro env repair", "summary": "重装运行环境（重新下载识别用的游戏原图）", "expires_at": 4102444800, "access": "write"}
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		onTool("job_frame", "出错时的画面")
		onTool("job_advise", "命中：游戏原图没装全")
		onTool("doctor", "游戏原图 · 饮料 0 / 20")
		return Reply{Text: "这局停在选饮料：画面上 3 个饮料一个都没认出来。自检显示识别用的饮料原图是 0 张，运行环境下载时原图包没下完。\n\n修复：重装运行环境（约 125 MB，网络差时开着代理），装好后从开局页续跑这一局。要现在重装吗？",
			Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
	}
	a, run := newTestApp(newMem(), call, ask, viewReg())
	a.d.HasModel = func() bool { return true }
	a.d.AssistantOn = func() bool { return true }
	a.d.Permission = func() string { return PermAll }
	failJob(a, call, run)
	tt := ui.NewTester(a.View, 1280, 800)
	tt.SetScale(2)
	tt.Frame()
	tt.Advance(600 * time.Millisecond)
	tt.Frame()
	save(tt, "analysis-toast")
	_ = tt.Click("看 AI 分析")
	tt.Frame()
	tt.Frame()
	save(tt, "analysis-thread")

	// 分析还没回来时点「看 AI 分析」看到的样子
	call3 := liveCall("running")
	call3.resp["job advise j7"] = advise()
	c, _ := newTestApp(newMem(), call3, ask, viewReg())
	c.d.HasModel = func() bool { return true }
	c.d.AssistantOn = func() bool { return true }
	c.afterFailure(nil, "j7", "初 · 月村手毬", "SELECT_DRINK：饮料候选都没认出")
	c.Select(c.Threads()[0].ID)
	c.SetMode(ModeChat)
	tt3 := ui.NewTester(c.View, 1280, 800)
	tt3.SetScale(2)
	tt3.Frame()
	tt3.Frame()
	save(tt3, "analysis-pending")

	call2 := liveCall("running")
	call2.resp["job advise j7"] = advise()
	b, run2 := newTestApp(newMem(), call2, nil, viewReg())
	b.d.HasModel = func() bool { return false }
	b.d.AssistantOn = func() bool { return true }
	b.NewThread()
	b.SetMode(ModeChat)
	ownJob(b, "j7")
	failJob(b, call2, run2)
	tt2 := ui.NewTester(b.View, 1280, 800)
	tt2.SetScale(2)
	tt2.Frame()
	tt2.Advance(600 * time.Millisecond)
	tt2.Frame()
	save(tt2, "analysis-fallback")
}
