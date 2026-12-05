package kit

import (
	"bytes"
	"image"
	_ "image/jpeg" // 游戏画面截图是 jpg / png
	_ "image/png"
	"os"
	"sync"

	"github.com/egoist/mygo/ui"
)

// 黑屏判定：缩成约 48×48 个采样点，亮度超过 brightLuma 的点不到 brightShare 就算黑屏。
// 游戏没连上 / 窗口被挡住 / 锁屏时截到的是整张黑图（12-03 用户：运行状态里「最后一帧」一大块黑）。
const (
	blankSamples = 48
	brightLuma   = 40
	brightShare  = 0.01
)

var (
	blankMu  sync.Mutex
	blankMap = map[string]bool{}
)

// GameFrame 读一张游戏画面截图。整张几乎全黑时当没有画面：返回 nil、blank=true（调用方画预设图并写原因）；
// 读不到返回 nil、blank=false。黑屏判定按路径和修改时间缓存，每一帧重画不重复解码。
func GameFrame(path string) (*ui.Bitmap, bool) {
	b := Bitmap(path)
	if b == nil {
		return nil, false
	}
	st, err := os.Stat(path)
	if err != nil {
		return b, false
	}
	key := path + "@" + st.ModTime().String()
	blankMu.Lock()
	blank, ok := blankMap[key]
	blankMu.Unlock()
	if !ok {
		blank = isBlankImage(path)
		blankMu.Lock()
		if len(blankMap) > 4*MaxBitmaps { // 只是缓存：满了清空重来
			blankMap = map[string]bool{}
		}
		blankMap[key] = blank
		blankMu.Unlock()
	}
	if blank {
		return nil, true
	}
	return b, false
}

func isBlankImage(path string) bool {
	data, err := os.ReadFile(path)
	if err != nil {
		return false
	}
	img, _, err := image.Decode(bytes.NewReader(data))
	if err != nil {
		return false // 解不了（webp 等）：不判黑屏，照常交给 Bitmap
	}
	r := img.Bounds()
	if r.Dx() == 0 || r.Dy() == 0 {
		return false
	}
	bright, total := 0, 0
	for i := 0; i < blankSamples; i++ {
		y := r.Min.Y + (2*i+1)*r.Dy()/(2*blankSamples)
		for j := 0; j < blankSamples; j++ {
			x := r.Min.X + (2*j+1)*r.Dx()/(2*blankSamples)
			cr, cg, cb, _ := img.At(x, y).RGBA()
			luma := (299*cr + 587*cg + 114*cb) / 1000 >> 8
			if luma > brightLuma {
				bright++
			}
			total++
		}
	}
	return float64(bright) < brightShare*float64(total)
}

// FrameThumb 是游戏画面的圆角小图（对话里任务卡左边那张）：截到黑屏和没有画面一样，画浅色占位，不留一块黑。
func FrameThumb(c *ui.Context, path string, w, h, r float32) {
	if b, _ := GameFrame(path); b != nil {
		ui.Image(c, b).Size(w, h).Fit(ui.Cover).Radius(r).Shrink(0)
		return
	}
	ui.Box(c).Size(w, h).Radius(r).Background(Surface2).Border(Hair, Line).Shrink(0)
}
