package kit

import (
	"strconv"

	"github.com/egoist/mygo/ui"
)

// Tabs 是一排圆角分段按钮（设置页分页、插件页「市场 / 已安装」、详情「说明 / 权限 / 版本」）。
// 选中的橙色浅底 + 橙描边，其余白底细线；sel 越界时一个都不选中。点了换 *sel，返回这一帧有没有换。
// 每个按钮的 Key 是 key-序号。
func Tabs(c *ui.Context, key string, sel *int, labels ...string) bool {
	changed := false
	ui.Row(c).Key(key).Role(ui.RoleTabList).Gap(S2).Wrap().AlignItems(ui.Center).Children(func() {
		for i, label := range labels {
			// 读屏软件读成「分页、选中」：配色只是看的，选中状态要另外告诉它
			b := ui.Button(c, label).Key(key+"-"+strconv.Itoa(i)).Role(ui.RoleTab).AccessSelected(i == *sel).
				FontSize(FNote).Padding(S1, S4).Radius(99)
			if i == *sel {
				b = b.Background(BrandT).TextColor(WarnInk).Border(Hair, Warn)
			} else {
				b = b.Background(CardBg).TextColor(Ink2).Border(Hair, Line)
			}
			if b.Clicked() && *sel != i {
				*sel, changed = i, true
			}
		}
	})
	return changed
}
