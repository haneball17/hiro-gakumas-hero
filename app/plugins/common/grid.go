package common

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
)

// GridView 是设置「卡片显示：网格」（设置 → 常规与培育 → 界面，settings.json 的 library_grid）：main 里接上设置缓存，
// 没接（测试）= 列表。资料库三类卡和偶像卡选择器每帧问一次，要快。
var GridView func() bool

// Grid 是现在按不按网格显示卡片（缺省列表）。
func Grid() bool { return GridView != nil && GridView() }

// PageRange 把 page 夹在 [0, 页数) 里，返回这一页的 [from, to) 和总页数（没有条目也算 1 页）。
func PageRange(n, size int, page *int) (from, to, pages int) {
	pages = max(1, (n+size-1)/size)
	*page = min(max(*page, 0), pages-1)
	from = *page * size
	return from, min(from+size, n), pages
}

// Pager 画「上一页 · 2 / 5 页 · 下一页」；只有一页时不画。
func Pager(c *ui.Context, key string, page *int, pages int) {
	if pages <= 1 {
		return
	}
	ui.Row(c).Key(key).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		if kit.Secondary(c, "上一页").Key(key+"-prev").Disabled(*page <= 0).Clicked() && *page > 0 {
			*page--
		}
		kit.Note(c, fmt.Sprintf("%d / %d 页", *page+1, pages))
		if kit.Secondary(c, "下一页").Key(key+"-next").Disabled(*page >= pages-1).Clicked() && *page < pages-1 {
			*page++
		}
	})
}

// PackDir 是 HIRO_HOME/src 用的识别素材包目录（同 hiro.defaults.assets.repo_pack_dir）：源码里的 assets/pack；
// 分离式发布时源码里只有指针文件 .hiro-assets-pack，指向 HIRO_HOME/shared/assets-pack/<hash>。都没有返回 ""。
// 要读文件，别在 view 里每帧调。
func PackDir(home string) string {
	if home == "" {
		return ""
	}
	src := filepath.Join(home, "src")
	if p := filepath.Join(src, "assets", "pack"); isFile(filepath.Join(p, "manifest.json")) {
		return p
	}
	if b, err := os.ReadFile(filepath.Join(src, ".hiro-assets-pack")); err == nil {
		// PowerShell 5.1 写的指针带 BOM（同 read_pack_pointer）
		p := strings.TrimSpace(strings.TrimPrefix(string(b), "\ufeff"))
		if st, err := os.Stat(p); p != "" && err == nil && st.IsDir() {
			return p
		}
	}
	return ""
}

func isFile(p string) bool {
	st, err := os.Stat(p)
	return err == nil && !st.IsDir()
}
