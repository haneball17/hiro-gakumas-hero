package shell

import (
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
)

// 没配模型时的占位字在对话栏最窄时（MinChatWidth，面板开着）也要排成一行：输入框不按占位字长高，折行会被裁（#600 审）。
func TestNoModelPlaceholderFitsOneLine(t *testing.T) {
	w := MinChatWidth - 2*24 - kit.S5 - kit.S3 // 对话栏最窄 − 两边内边距 − 输入框左右内边距
	height := func(s string) float32 {
		tt := ui.NewTester(func(c *ui.Context) {
			ui.Column(c).Width(w).Children(func() { ui.Text(c, s).FontSize(kit.FBody) })
		}, 600, 400)
		r, ok := tt.Find(s)
		if !ok {
			t.Fatalf("没排出 %q", s)
		}
		return r.H
	}
	if one, got := height("一"), height(NoModelPlaceholder); got > one+0.5 {
		t.Errorf("占位字 %q 在 %.0f 宽里折行了：高 %.1f（一行 %.1f）", NoModelPlaceholder, w, got, one)
	}
}
