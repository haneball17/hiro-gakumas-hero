package kit

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"
)

func TestSourceTagShowsChineseLabel(t *testing.T) {
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Row(c).Children(func() {
			SourceTag(c, "gnrpa")
			SourceTag(c, "deepseek")
			StatePill(c, "running")
		})
	}, 400, 60)
	for _, s := range []string{"算法", "LLM", "运行中"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q：%q", s, tt.Texts())
		}
	}
}

func TestPrimaryButtonClicks(t *testing.T) {
	n := 0
	tt := ui.NewTester(func(c *ui.Context) {
		if Primary(c, "开始").Clicked() {
			n++
		}
	}, 200, 60)
	if err := tt.Click("开始"); err != nil {
		t.Fatal(err)
	}
	if n != 1 {
		t.Errorf("点了 %d 次", n)
	}
}

// I8：位图缓存有上限，长局截图不会一直占内存。
func TestBitmapCacheIsBounded(t *testing.T) {
	dir := t.TempDir()
	png1 := []byte{0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n', 0, 0, 0, 13, 'I', 'H', 'D', 'R', 0, 0, 0, 1, 0, 0, 0, 1, 8, 6, 0, 0, 0, 0x1f, 0x15, 0xc4, 0x89, 0, 0, 0, 13, 'I', 'D', 'A', 'T', 0x78, 0x9c, 0x63, 0xf8, 0xcf, 0xc0, 0xf0, 0x1f, 0, 0x05, 0x00, 0x01, 0xff, 0x89, 0x99, 0x3d, 0x1d, 0, 0, 0, 0, 'I', 'E', 'N', 'D', 0xae, 0x42, 0x60, 0x82}
	for i := 0; i < MaxBitmaps+40; i++ {
		p := filepath.Join(dir, fmt.Sprintf("%d.png", i))
		_ = os.WriteFile(p, png1, 0o644)
		Bitmap(p)
	}
	if n := bitmapCount(); n > MaxBitmaps {
		t.Errorf("缓存了 %d 张，上限 %d", n, MaxBitmaps)
	}
}

// #262 审查：KV 键列定宽，同一组的值左边缘对齐；更长的键省略，悬停（Tooltip）看全名。
func TestKVAlignsValuesAndTruncatesLongKeys(t *testing.T) {
	const long = "这是一个特别长的键名字"
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Column(c).Children(func() {
			KV(c, "对手", "值甲")
			KV(c, "竞赛对手", "值乙")
			KV(c, long, "值丙")
		})
	}, 400, 200)
	var xs []float32
	for _, v := range []string{"值甲", "值乙", "值丙"} {
		r, ok := tt.Find(v)
		if !ok {
			t.Fatalf("没有 %q：%q", v, tt.Texts())
		}
		xs = append(xs, r.X)
	}
	if xs[0] != xs[1] || xs[1] != xs[2] {
		t.Errorf("同组值左边缘不齐：%v", xs)
	}
	found := false
	for _, a := range tt.AccessAll() {
		if a.Description == long {
			found = true
			short, _ := tt.Find("对手")
			if a.Bounds.W > 64.5 || a.Bounds.H > short.H+0.5 { // 定宽、单行省略（不折成两行）
				t.Errorf("长键没截断成一行：%v（短键 %v）", a.Bounds, short)
			}
		}
	}
	if !found {
		t.Errorf("长键悬停要有全名")
	}
}
