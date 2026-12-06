package shell

import (
	"context"
	"image/png"
	"os"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/cockpit"
)

// 设了 HIRO_PREVIEW_OUT 才画：玩家让 AI 整理错误信息后，对话里的「错误信息已整理好」卡，点「复制为群消息」前后两张（界面验收用，PNG 不进仓库）
func TestPreviewIssueReportCard(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	ask := func(_ context.Context, _ []Turn, _, _ string, onTool func(string, string)) (Reply, error) {
		onTool("report_bundle", "打包任务 J9 的材料")
		return Reply{Text: "材料整理好了：zip 在下面卡上写的位置。点「去 GitHub 提交」会打开预填好的 issue，把 zip 拖进去；也可以复制成群消息发到交流群。\n\n提交前请补一下「复现」那一行（第几次出现、之前做了什么）。截图里可能有你的游戏昵称和 ID，介意的话先自己打码。",
			Cards: []plugin.Card{{"type": "issue-report", "data": map[string]any{
				"zip":           "C:\\Users\\player\\AppData\\Local\\hiro\\reports\\issue-J9.zip",
				"frames":        6,
				"issue_title":   "[出错] N.I.A · 藤田ことね：SELECT_DRINK：饮料候选都没认出",
				"issue_body":    "【现象】N.I.A · 藤田ことね 出错停下：SELECT_DRINK：饮料候选都没认出\n【复现】（请补充）\n【环境】初星助手 0.1.3 · Windows 10 AMD64 · 自检不正常的项：游戏原图：饮料 0 张\n【附件】任务 J9 的材料包",
				"issue_url":     "https://github.com/matto49/hiro-gakumas-hero/issues/new?title=x",
				"group_message": "【初星助手报错】……",
				"privacy_note":  "截图里可能有你的游戏昵称和 ID，介意的话提交前自己打码；密钥和账号密码已经去掉。"}}}}, nil
	}
	reg := viewReg()
	reg.Add(cockpit.New())
	a, run := newTestApp(newMem(), &fakeCall{}, ask, reg)
	tt := ui.NewTester(a.View, 1280, 800)
	tt.SetScale(2)
	tt.Type("刚才那局出错了，帮我整理一下错误信息发给开发者")
	tt.Key(0, ui.KeyEnter)
	run.Drain()
	tt.Frame()
	tt.Frame()
	save := func(name string) {
		_ = os.MkdirAll(out, 0o755)
		w, err := os.Create(filepath.Join(out, name+".png"))
		if err != nil {
			t.Fatal(err)
		}
		defer w.Close()
		_ = png.Encode(w, tt.Image())
	}
	save("issue-card")
	if err := tt.Click("复制为群消息"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	save("issue-card-copied")
}
