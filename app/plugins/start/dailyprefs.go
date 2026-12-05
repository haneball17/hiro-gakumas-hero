package start

import (
	"encoding/json"
	"errors"
	"io/fs"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"syscall"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 日常页的选项（竞赛对手、商店、体力商店、免费刷新、硬币扭蛋）记在 HIRO_HOME/daily-prefs.json，下次打开、
// 首页和输入框上面的「领日常奖励」都按上次选的（11-27 用户：原来每次打开都回到缺省，竞赛打哪个、商店买什么要重新选）。
// 没有这个文件时是缺省（不买、不抽、打综合力最低的），和原来一样。

type dailyPrefs struct {
	ContestPick int       `json:"contest_pick"`
	ShopMode    int       `json:"shop_mode"`
	ShopItems   string    `json:"shop_items"`
	ShopRefresh bool      `json:"shop_refresh"`
	ShopAP      [4]bool   `json:"shop_ap"`
	GachaMode   int       `json:"gacha_mode"`
	GachaN      [4]string `json:"gacha_n"`
	// Skip 是日常清单里没勾的项（逗号分隔、按名字排序；硬币扭蛋看 GachaMode）。没有 = 全做（11-30）
	Skip string `json:"skip,omitempty"`
}

func (s *state) dailyNow() dailyPrefs {
	var skip []string
	for id, off := range s.skip {
		if off {
			skip = append(skip, id)
		}
	}
	sort.Strings(skip)
	return dailyPrefs{s.contestPick, s.shopMode, s.shopItems, s.shopRefresh, s.shopAP, s.gachaMode, s.gachaN, strings.Join(skip, ",")}
}

// dailyLoad 读一次存着的日常选项（读不到、写错了的项照缺省）。
func (s *state) dailyLoad(h plugin.Host) {
	if s.dailyLoaded {
		return
	}
	s.dailyLoaded = true
	if h == nil || h.Home() == "" {
		return
	}
	s.dailyPath = filepath.Join(h.Home(), "daily-prefs.json")
	var p dailyPrefs
	if b, err := os.ReadFile(s.dailyPath); err == nil && json.Unmarshal(b, &p) == nil {
		clamp := func(v, hi int) int {
			if v < 0 || v > hi {
				return 0
			}
			return v
		}
		p.ContestPick, p.ShopMode, p.GachaMode = clamp(p.ContestPick, 3), clamp(p.ShopMode, 2), clamp(p.GachaMode, 2)
		s.contestPick, s.shopMode, s.shopItems, s.shopRefresh = p.ContestPick, p.ShopMode, p.ShopItems, p.ShopRefresh
		s.shopAP, s.gachaMode, s.gachaN = p.ShopAP, p.GachaMode, p.GachaN
		s.skip = map[string]bool{}
		for _, id := range strings.Split(p.Skip, ",") {
			for _, t := range dailyTasks { // 认不出的项不记（以后改名的旧文件）
				if t.id == id && id != "coin_gacha" {
					s.skip[id] = true
				}
			}
		}
	}
	if len(s.skip) == 0 && !s.shopBuys() {
		// 没记过勾选（新装、11-30 以前的旧文件）而且商店什么都不买：商店缺省不勾（设计稿；命令不变，原来也是空跑）
		s.skip = map[string]bool{"shop": true}
	}
	s.dailySaved = s.dailyNow()
}

// dailySave 选项改了就写盘（每帧比一次，没改不写）。写不成时记下原因给日常页显示，下一帧再试（CodeRabbit #217）。
func (s *state) dailySave() {
	if s.dailyPath == "" {
		return
	}
	now := s.dailyNow()
	if now == s.dailySaved {
		return
	}
	b, err := json.MarshalIndent(now, "", "  ")
	if err == nil {
		err = os.WriteFile(s.dailyPath, b, 0o644)
	}
	if err != nil {
		why := saveErrText(err)
		if why != s.dailyErr { // 每帧都会重试：原始错误只在原因变了时记一次日志
			log.Printf("日常选项存盘失败（%s）：%v", s.dailyPath, err)
		}
		s.dailyErr = why
		return
	}
	s.dailySaved, s.dailyErr = now, ""
}

// saveErrText 把存盘错误说成玩家看得懂的一句（原始错误进日志；CodeRabbit #217）。
func saveErrText(err error) string {
	switch {
	case errors.Is(err, fs.ErrPermission):
		return "没有写入权限"
	case errors.Is(err, syscall.ENOSPC):
		return "磁盘空间不足"
	case errors.Is(err, fs.ErrNotExist):
		return "数据目录不存在"
	default:
		return "写入 daily-prefs.json 失败"
	}
}
