package kit

import (
	"image"
	"image/color"
	"image/jpeg"
	"os"
	"path/filepath"
	"testing"
)

func writeJPEG(t *testing.T, path string, fill func(x, y int) color.Color) {
	t.Helper()
	img := image.NewRGBA(image.Rect(0, 0, 72, 128))
	for y := 0; y < 128; y++ {
		for x := 0; x < 72; x++ {
			img.Set(x, y, fill(x, y))
		}
	}
	f, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if err := jpeg.Encode(f, img, &jpeg.Options{Quality: 90}); err != nil {
		t.Fatal(err)
	}
}

// 12-03 用户：游戏没连上时截到的是整张黑图，运行状态里「最后一帧」一大块黑；黑屏当没有画面，换预设图
func TestGameFrameTreatsBlackScreenAsBlank(t *testing.T) {
	dir := t.TempDir()
	black := filepath.Join(dir, "black.jpg")
	writeJPEG(t, black, func(x, y int) color.Color { return color.RGBA{2, 2, 3, 255} })
	if b, blank := GameFrame(black); b != nil || !blank {
		t.Errorf("黑屏应当作没有画面：bitmap=%v blank=%v", b != nil, blank)
	}
	game := filepath.Join(dir, "game.jpg")
	writeJPEG(t, game, func(x, y int) color.Color {
		if y > 90 { // 深色背景上有一块亮的界面（像加载页 / 夜景）：不算黑屏
			return color.RGBA{230, 120, 40, 255}
		}
		return color.RGBA{10, 10, 20, 255}
	})
	if b, blank := GameFrame(game); b == nil || blank {
		t.Errorf("正常画面应照常显示：bitmap=%v blank=%v", b != nil, blank)
	}
	if b, blank := GameFrame(filepath.Join(dir, "missing.jpg")); b != nil || blank {
		t.Errorf("没有文件：不是黑屏，就是没有画面")
	}
}
