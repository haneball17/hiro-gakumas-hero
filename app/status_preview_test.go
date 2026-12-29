package main

import (
	"context"
	"encoding/json"
	"fmt"
	"image/png"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/shell"
)

// 游戏运行现状页的离屏预览（设计 docs/ryugi/specs/2026-11-29-run-status-page-design.md §4）：设了 HIRO_PREVIEW_OUT 才画。
// 画面图放 HIRO_PREVIEW_ASSETS/frame.jpg（游戏截图不进仓库）。
//
//	HIRO_PREVIEW_OUT=.preview HIRO_PREVIEW_ASSETS=<目录> go test -run TestPreviewRunStatus .
func TestPreviewRunStatus(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	frame := ""
	if a := os.Getenv("HIRO_PREVIEW_ASSETS"); a != "" {
		frame = filepath.Join(a, "frame.jpg")
	}
	now := time.Now()
	ts := func(d time.Duration) float64 { return float64(now.Add(-d).Unix()) }
	collect := "一键全收集：首页数值 → 偶像卡 → 支援卡 → 编成 → 回忆（12 片全读）（只读，不改编成）"
	daily := "领日常奖励：商店不买；硬币扭蛋不抽；竞赛挑综合力最低的对手"
	ev := func(seq int, at time.Duration, typ, text string, extra map[string]any) map[string]any {
		e := map[string]any{"seq": seq, "t": ts(at), "type": typ, "text": text}
		for k, v := range extra {
			e[k] = v
		}
		return e
	}
	scenes := []struct {
		name, status string
		events       []map[string]any
		screen       string
		chat         bool
		w, h         int
	}{
		{name: "run-status-1-scan", status: fmt.Sprintf(`{"current":{"id":"j8","kind":"collect-all","state":"running","summary":%q,"started_at":%v},"recent":[]}`, collect, ts(27*time.Minute)),
			events: []map[string]any{
				ev(0, 27*time.Minute, "start", collect, nil),
				ev(1, 27*time.Minute, "log", "一键全收集：第 1/5 步 首页数值", nil),
				ev(2, 25*time.Minute, "log", "一键全收集：首页数值已入库 1 条", nil),
				ev(3, 25*time.Minute, "log", "一键全收集：第 2/5 步 偶像卡", nil),
				ev(4, 18*time.Minute, "log", "一键全收集：偶像卡已入库 42 条", nil),
				ev(5, 18*time.Minute, "log", "一键全收集：第 3/5 步 支援卡", nil),
				ev(6, 9*time.Minute, "log", "一键全收集：支援卡已入库 88 条", nil),
				ev(7, 9*time.Minute, "log", "一键全收集：第 4/5 步 编成", nil),
				ev(8, 5*time.Minute, "log", "一键全收集：编成已入库 10 条", nil),
				ev(9, 5*time.Minute, "log", "一键全收集：第 5/5 步 回忆", nil),
				ev(10, 4*time.Second, "log", "[2026-11-29 01:20:00,000] [INFO] [hiro.memory_scan] 回忆扫描：第 5 页，已读 33 格，已用 4 分钟（第一次要把回忆全读一遍，回忆多的账号要半小时以上，扫完会自己停）", nil),
				ev(11, 2*time.Second, "frame", "", map[string]any{"frame": frame}),
			}, w: 1280, h: 800},
		{name: "run-status-2-play", status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"开一局「初」REGULAR（藤田琴音）","started_at":%v},"recent":[]}`, ts(12*time.Minute)),
			events: func() []map[string]any {
				steps := [][3]string{{"EVENT_CHOICE", "rule", "选第 2 个选项（体力 +）"}, {"SELECT_DRINK", "deepseek", "画面没认出来，问了一下 LLM"}, {"SELECT_CARD", "gnrpa", "拿「アイドル宣言」，集中流核心"}, {"ACTION_SELECT", "gnrpa", "声乐课「レッスン」：声乐离上限还差 210"}, {"SHOP", "gnrpa", "P 点数 241：买「青汁」，下周考试前回体力"}}
				var out []map[string]any
				for i, s := range steps {
					out = append(out, ev(i, time.Duration(len(steps)-i)*90*time.Second, "step", s[2], map[string]any{"step": i + 1, "page": s[0], "source": s[1], "frame": frame}))
				}
				return append(out, ev(len(steps), 7*time.Second, "progress", "读取审查日程", map[string]any{"page": "HIF_EXAM"}),
					ev(len(steps)+1, 3*time.Second, "frame", "", map[string]any{"frame": frame}))
			}(), w: 1280, h: 800},
		{name: "run-status-3-failed", status: fmt.Sprintf(`{"current":null,"recent":[{"id":"j6","kind":"daily","state":"failed","summary":%q,"started_at":%v,"ended_at":%v,"reason":"礼物出错（ResumeBlocked: 回首页：60s 没完成）"}]}`, daily, ts(40*time.Minute), ts(39*time.Minute)),
			events: []map[string]any{
				ev(0, 40*time.Minute, "start", daily, nil),
				ev(1, 40*time.Minute, "log", "活動費：领了", nil),
				ev(2, 39*time.Minute, "log", "礼物：回首页 60 秒没完成", nil),
				ev(3, 39*time.Minute, "frame", "", map[string]any{"frame": frame}),
				ev(4, 39*time.Minute, "failed", "", map[string]any{"reason": "礼物出错（ResumeBlocked: 回首页：60s 没完成）"}),
			}, w: 1280, h: 800},
		{name: "run-status-4-idle", status: fmt.Sprintf(`{"current":null,"recent":[{"id":"j5","kind":"collect-all","state":"done","summary":%q,"started_at":%v,"ended_at":%v}]}`, collect, ts(70*time.Minute), ts(41*time.Minute)),
			events: []map[string]any{ev(0, 70*time.Minute, "start", collect, nil), ev(1, 41*time.Minute, "done", "首页数值 1 条；偶像卡 42 条；支援卡 88 条；编成 10 条；回忆 156 条", nil)},
			screen: frame, w: 1280, h: 800},
		// #454：回忆按片扫描写「第 N / 共 M 片（流派 · 模式）」和这片读了多少
		{name: "run-status-6-slices", status: fmt.Sprintf(`{"current":{"id":"j9","kind":"collect-all","state":"running","summary":%q,"started_at":%v},"recent":[]}`, collect, ts(41*time.Minute)),
			events: []map[string]any{
				ev(0, 41*time.Minute, "start", collect, nil),
				ev(1, 14*time.Minute, "log", "一键全收集：第 5/5 步 回忆", nil),
				ev(2, 12*time.Minute, "log", "回忆扫描 第 1 / 12 片（センス · 初）：读了 96 份", nil),
				ev(3, 9*time.Minute, "log", "回忆扫描 第 2 / 12 片（センス · N.I.A）：读了 71 份", nil),
				ev(4, 8*time.Minute, "log", "回忆扫描 第 3 / 12 片（センス · H.I.F）：开始从头读", nil),
				ev(5, 4*time.Second, "log", "[2026-12-08 10:20:00,000] [INFO] [hiro.produce.memory_picker] 回忆扫描 第 3 / 12 片（センス · H.I.F）：第 22 页，这片已读 134 张，已用 7 分钟", nil),
				ev(6, 2*time.Second, "frame", "", map[string]any{"frame": frame}),
			}, w: 1280, h: 800},
		{name: "run-status-5-panel", status: fmt.Sprintf(`{"current":{"id":"j8","kind":"collect-all","state":"running","summary":%q,"started_at":%v},"recent":[]}`, collect, ts(27*time.Minute)),
			chat: true, w: 1280, h: 900},
	}
	scenes[5].events = scenes[4].events // 对话右侧面板：同样是按片扫描（#454）
	for _, sc := range scenes {
		resp := func(args []string) hiroapi.Result {
			key := args[0]
			if len(args) > 1 {
				key += " " + args[1]
			}
			var data string
			switch key {
			case "run status":
				data = sc.status
			case "run events":
				b, _ := json.Marshal(map[string]any{"state": "", "events": sc.events})
				data = string(b)
			case "game screen":
				if sc.screen == "" {
					return hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "unavailable", Message: "连不上游戏：找不到游戏窗口"}}
				}
				data = fmt.Sprintf(`{"path":%q,"width":720,"height":1280}`, sc.screen)
			default:
				data = `{}`
			}
			return hiroapi.Result{OK: true, Data: json.RawMessage(data)}
		}
		home := t.TempDir()
		a := &Assistant{Home: home, Keys: fileKeys{Path: filepath.Join(home, "model-keys.json")}}
		open := ""
		if sc.chat {
			open = "chat"
		}
		_ = a.Save(Settings{Provider: "deepseek", Model: "deepseek-flash", WizardDone: true, OpenIn: open}, "sk-preview-not-real")
		run := &shell.SyncRunner{}
		app := buildApp(appDeps{Home: home, Call: func(_ context.Context, args []string) hiroapi.Result { return resp(args) },
			Assistant: a, Bootstrap: &Bootstrap{Home: home, Hiro: &Hiro{}}, Run: run, Ready: func(context.Context) bool { return true }})
		tt := ui.NewTester(app.View, sc.w, sc.h)
		tt.SetScale(2)
		settle := func() {
			for i := 0; i < 8; i++ {
				tt.Frame()
				if run.Drain() == 0 {
					break
				}
			}
			tt.Frame()
		}
		settle()
		app.PollJobs()
		settle()
		app.OpenPanel("cockpit", "")
		settle()
		app.PollJobs()
		settle()
		settle()
		_ = os.MkdirAll(out, 0o755)
		f, err := os.Create(filepath.Join(out, sc.name+".png"))
		if err != nil {
			t.Fatal(err)
		}
		if err := png.Encode(f, tt.Image()); err != nil {
			t.Fatal(err)
		}
		f.Close()
	}
}
