package cockpit

import (
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 设计 2026-12-04「整理错误信息」：对话里的「错误信息已整理好」卡：去 GitHub 提交、复制 issue 正文、复制群消息，提醒截图里有昵称
func TestIssueReportCard(t *testing.T) {
	p := New()
	h := plugintest.New(map[string]string{})
	card := plugin.Card{"type": "issue-report", "data": map[string]any{
		"zip": "/home/x/reports/issue-J9.zip", "frames": 3, "issue_title": "[出错] N.I.A", "issue_body": "【现象】……",
		"issue_url": "https://github.com/matto49/hiro-gakumas-hero/issues/new?title=x", "group_message": "【初星助手报错】……",
		"privacy_note": "截图里可能有你的游戏昵称和 ID"}}
	view, ok := p.Cards["issue-report"]
	if !ok {
		t.Fatal("没注册 issue-report 卡")
	}
	tt := ui.NewTester(func(c *ui.Context) { ui.Column(c).Children(func() { view(c, h, card) }) }, 640, 600)
	tt.Frame()
	for _, s := range []string{"错误信息已整理好", "issue-J9.zip", "去 GitHub 提交", "复制 issue 正文", "复制为群消息", "昵称"} {
		if !strings.Contains(strings.Join(tt.Texts(), "|"), s) {
			t.Errorf("卡上没有 %q：%q", s, tt.Texts())
		}
	}
	if err := tt.Click("复制为群消息"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !strings.Contains(strings.Join(tt.Texts(), "|"), "已复制") {
		t.Errorf("点了复制应提示已复制：%q", tt.Texts())
	}
}
