package extplugin

import (
	"testing"

	"github.com/egoist/mygo/ui"
)

// segmented：点另一项发 event，value 是选中项的下标
func TestSegmentedSendsSelectedIndex(t *testing.T) {
	seen := ""
	v := view{onEvent: func(id, value string, edit bool) { seen = id + "=" + value }}
	tt := ui.NewTester(func(c *ui.Context) {
		v.render(c, Node{Type: "segmented", ID: "lang", Text: "识别语言", Options: []string{"日文", "汉化"}, Selected: 1}, "settings")
	}, 380, 120)
	tt.Frame()
	if err := tt.Click("日文"); err != nil {
		t.Fatal(err)
	}
	if seen != "lang=0" {
		t.Fatalf("选择日文发送了 %q", seen)
	}
}
