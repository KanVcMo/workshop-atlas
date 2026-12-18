/* 工坊星图 · 前端逻辑
 *
 * 三个不能妥协的规则：
 *   1. 「必需依赖」与「建议加载顺序」永远分开，绝不合并计数。
 *      真实数据里硬依赖只有 3 条，软加载顺序有 358 条，混在一起会让人装错东西。
 *   2. 「被依赖」给四个口径（必需 / 可选 / 建议参照 / 传递），不给单一热度分。
 *   3. 机器字段为空但正文提到依赖的模组，必须提示，不能显示成「无依赖」。
 */

(function () {
  "use strict";

  var STATE_KEY = "atlas.theme";
  var FS_KEY = "atlas.fs";
  var state = {
    atlas: null,
    mods: [],
    byId: {},
    selectedId: null,
    search: "",
    filter: "all",
    theme: "light",
    fs: "compact",
    translated: {},
    translating: false,
    view: "subscribe",
    subSearch: "",
    // 游戏维度：「all」是全部游戏，其余为 atlas.games[].id。
    // 这一层在标签导航之前，因为它决定「有哪些标签」——两套标签是互不重叠的词汇表，
    // 把 23 个类目混在一行里排，用户会看到「服装」「武器」「地图」「素材」并列，
    // 分不清哪个属于哪个游戏。
    subGame: "all",
    subGroup: "all",
    subOpen: {},
    subTagsOpen: {},
    subExpand: {},
    scopeOpen: false,
    // 「全部」视图的同屏去重台账：按渲染顺序累计已展示的模组。
    // 每次重绘前必须清空，否则第二次渲染会一张都不显示。
    subSeen: {},
  };

  var el = {
    list: document.getElementById("mod-list"),
    count: document.getElementById("count-line"),
    search: document.getElementById("search"),
    filters: document.getElementById("filters"),
    main: document.getElementById("main"),
    themeToggle: document.getElementById("theme-toggle"),
    themeIcon: document.getElementById("theme-icon"),
    fsToggle: document.getElementById("fs-toggle"),
    rescan: document.getElementById("rescan"),
    subRoot: document.getElementById("sub-root"),
    subScroll: document.getElementById("sub-scroll"),
    subSearch: document.getElementById("sub-search"),
    subCount: document.getElementById("sub-count"),
    subScope: document.getElementById("sub-scope-text"),
    subScopeMore: document.getElementById("sub-scope-more"),
    subScopeFull: document.getElementById("sub-scope-full"),
    subGame: document.getElementById("sub-game"),
    subNav: document.getElementById("sub-nav"),
    subGroups: document.getElementById("sub-groups"),
    layout: document.getElementById("layout"),
    viewSub: document.getElementById("view-sub"),
    viewDetail: document.getElementById("view-detail"),
  };

  // 工坊标签的中文对照。两套来源互不重叠，**这张表只负责显示名，不负责「有哪些标签」**：
  //   · Starbound 的 19 个标签来自工坊页面的 workshopTags HTML 区块（上游给什么就是什么）
  //   · Unturned 的 4 个标签是扫描器按目录结构推断的（Map / Asset / Spawns / Localization），
  //     暂存区没有工坊页面可抓、Config.json 也没有 Tag 字段
  // 所以分组来源必须是「数据里实际出现的标签并集」，否则新接入一个游戏时，
  // 那一批模组会因为标签不在本表里而既进不了任何组、也进不了「未标注标签」组（它们是有标签的），
  // 结果只能靠搜索找到——这是比「字小一号」严重一个量级的问题。
  // 实测中文签平均只有英文的 45% 宽：Musical Instruments and Songs 要 206px，
  // 译成「乐器乐曲」只要 70px。这是「标签大一点」不靠放大字号的真实解法。
  var TAG_CN = {
    "Armor and Clothes": "服装",
    "User Interface": "界面",
    "Character Improvements": "角色强化",
    Weapons: "武器",
    Miscellaneous: "杂项",
    Species: "种族",
    "NPCs and Creatures": "NPC 与生物",
    Mechanics: "机制",
    "Furniture and Objects": "家具物件",
    "Crafting and Building": "制作建造",
    Dungeons: "地牢",
    "In-Game Tools": "游戏内工具",
    "Vehicles and Mounts": "载具坐骑",
    "Cheats and God Items": "作弊道具",
    "Food and Farming": "食物农业",
    "Planets and Environments": "星球环境",
    Ships: "飞船",
    Quests: "任务",
    "Musical Instruments and Songs": "乐器乐曲",
    // Unturned 的结构推断标签
    Map: "地图",
    Asset: "素材",
    Spawns: "刷怪点",
    Localization: "本地化",
  };

  // 名称疑似汉化。判据只是名称关键词，不是工坊字段，措辞上必须留余地。
  var RE_PATCH = /SChinese|Schinese|Chinese|汉化|中文化|zh[_\-]?CN|Translation/i;


  // ---------------------------------------------------------------- 工具

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtNum(n) {
    return Number(n || 0).toLocaleString("zh-CN");
  }

  // 从 CSS 变量读当前真实字号（px 数字）。
  // 为什么不在 JS 里复制一份「13 / 14」：字号现在有三档，写在两处必然漂移——
  // 星图的截断与几何常量一旦和 CSS 里的真值不一致，文字就会被 textLength 压扁
  // 或者基线错位。这里读计算值，CSS 改成多少就是多少。
  // 拿不到时（元素还没渲染）退回 fallback，保证首次渲染不会算出 NaN。
  function readVarPx(selector, varName, fallback) {
    var el = document.querySelector(selector);
    if (!el) return fallback;
    var raw = getComputedStyle(el).getPropertyValue(varName).trim();
    var n = parseFloat(raw);
    return isFinite(n) && n > 0 ? n : fallback;
  }

  function fmtBytes(n) {
    if (!n) return "—";
    var units = ["B", "KB", "MB", "GB"];
    var i = 0;
    var v = Number(n);
    while (v >= 1024 && i < units.length - 1) {
      v /= 1024;
      i += 1;
    }
    return v.toFixed(v >= 10 || i === 0 ? 0 : 1) + " " + units[i];
  }

  function hasChinese(text) {
    return /[\u4e00-\u9fff]/.test(text || "");
  }

  function getTheme() {
    var stored = null;
    try {
      stored = localStorage.getItem(STATE_KEY);
    } catch (e) {}
    if (stored === "dark" || stored === "light") return stored;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  var SUN_ICON =
    '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><circle cx="8" cy="8" r="3.2"/><path d="M8 1v1.6M8 13.4V15M1 8h1.6M13.4 8H15M3.05 3.05l1.13 1.13M11.82 11.82l1.13 1.13M12.95 3.05l-1.13 1.13M4.18 11.82l-1.13 1.13"/></svg>';
  var MOON_ICON =
    '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M13.5 9.6A6 6 0 0 1 6.4 2.5a6 6 0 1 0 7.1 7.1z"/></svg>';

  function applyTheme(theme) {
    state.theme = theme;
    document.documentElement.setAttribute("data-theme", theme);
    el.themeIcon.innerHTML = theme === "dark" ? SUN_ICON : MOON_ICON;
    el.themeToggle.setAttribute(
      "aria-label",
      theme === "dark" ? "切换到浅色模式" : "切换到深色模式"
    );
    el.themeToggle.title = theme === "dark" ? "切换到浅色模式" : "切换到深色模式";
    try {
      localStorage.setItem(STATE_KEY, theme);
    } catch (e) {}
  }

  // ---------------------------------------------------------------- 字号三档

  // 三档阅读字号。用 <html data-fs> 切换，与 data-theme 同一处开关。
  // 为什么不放大到任意值：实测 medium（+1px）时卡片高 174→181px，
  // 1440×768 的首屏从 8 张掉到 4 张——第 3 个组块差 7px 放不下。
  // 这是「看得清」与「一屏看几张」的直接交换，所以给档位让用户选，
  // 默认停在 compact（等于旧版逐像素一致），不替用户决定。
  var FS_STEPS = ["compact", "medium", "large"];
  var FS_LABEL = { compact: "标准", medium: "大", large: "更大" };

  function getFs() {
    var stored = null;
    try {
      stored = localStorage.getItem(FS_KEY);
    } catch (e) {}
    return FS_STEPS.indexOf(stored) >= 0 ? stored : "compact";
  }

  function applyFontScale(step) {
    if (FS_STEPS.indexOf(step) < 0) step = "compact";
    state.fs = step;
    // compact 时把属性摘掉，让 :root 的原值直接生效——
    // 这样「不加 data-fs」与「加了 data-fs=compact」是同一条路径，
    // 不会出现两份数值要同步维护。
    if (step === "compact") {
      document.documentElement.removeAttribute("data-fs");
    } else {
      document.documentElement.setAttribute("data-fs", step);
    }
    if (el.fsToggle) {
      var text = "调整字号：" + FS_LABEL[step];
      el.fsToggle.setAttribute("aria-label", text);
      el.fsToggle.title = text;
      // 按钮自己也跟着档位变大小，这样「现在有多大」不用读 aria 就知道。
      el.fsToggle.setAttribute("data-fs-state", step);
    }
    try {
      localStorage.setItem(FS_KEY, step);
    } catch (e) {}
  }

  function cycleFontScale() {
    var i = FS_STEPS.indexOf(state.fs);
    applyFontScale(FS_STEPS[(i + 1) % FS_STEPS.length]);
  }

  // ---------------------------------------------------------------- 数据

  function loadAtlas(rebuild) {
    var url = "/api/atlas" + (rebuild ? "?rebuild=1" : "");
    return fetch(url, { headers: { Accept: "application/json" } })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .then(function (data) {
        if (data.error) throw new Error(data.error);
        state.atlas = data;
        state.mods = data.mods || [];
        state.byId = {};
        state.mods.forEach(function (m) {
          state.byId[m.id] = m;
        });
        if (!state.selectedId && state.mods.length) {
          var firstWithDeps = state.mods.filter(function (m) {
            return (m.requires && m.requires.length) || (m.dependents.required || []).length;
          })[0];
          state.selectedId = (firstWithDeps || state.mods[0]).id;
        }
      });
  }

  // ---------------------------------------------------------------- 扫描进度

  // 重新扫描期间只在按钮上写一行字（「扫描中 37/112」），不加进度条、不加模态框：
  // 台式机上 2000+ 模组要扫 20 秒以上，没有这行字用户会以为卡死；但为了这点信息
  // 弹个浮层反而挡住内容，代价过大。
  // 轮询间隔取 500ms：进度只在按钮文字上体现，100ms 完全是浪费请求。
  var SCAN_PROGRESS_INTERVAL = 500;
  // 当前这次扫描的轮询清理函数。放在模块作用域而不是按钮回调里，
  // 是为了连点两次「重新扫描」时能先停掉上一轮，不会叠出两个定时器。
  var stopScanProgress = null;

  function fetchScanProgress() {
    return fetch("/api/scan-progress", { headers: { Accept: "application/json" } })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      });
  }

  // 返回一个 stop()，调用方负责在所有结束路径上调用它。
  // 这样「扫描成功 / 扫描失败 / 请求本身报错」都会清掉定时器，
  // 否则定时器会一直打接口，用户关了页面才停。
  function startScanProgressPolling(onUpdate) {
    var timer = null;
    var stopped = false;
    function tick() {
      if (stopped) return;
      fetchScanProgress()
        .then(function (p) {
          if (stopped || !p || p.error) return;
          onUpdate(p);
        })
        .catch(function () {
          // 进度是提示信息，取不到就不更新，绝不因为进度请求失败而中断扫描。
        });
    }
    tick();
    timer = setInterval(tick, SCAN_PROGRESS_INTERVAL);
    return function stop() {
      stopped = true;
      if (timer) clearInterval(timer);
      timer = null;
    };
  }

  function scanProgressLabel(p) {
    var total = p && p.total ? Number(p.total) : 0;
    var done = p && p.done ? Number(p.done) : 0;
    if (total > 0) return "扫描中 " + Math.min(done, total) + "/" + total;
    return "扫描中…";
  }

  // ---------------------------------------------------------------- 侧栏

  function isDependencyTarget(mod) {
    var d = mod.dependents || {};
    return (
      (d.required && d.required.length) ||
      (d.optional && d.optional.length) ||
      (d.loadAfter && d.loadAfter.length) ||
      (d.loadBefore && d.loadBefore.length)
    );
  }

  function matchesFilter(mod, filter) {
    if (filter === "has-required") return !!(mod.requires && mod.requires.length);
    if (filter === "is-dependency") return !!isDependencyTarget(mod);
    if (filter === "untranslated") {
      return !!mod.description && !hasChinese(mod.description);
    }
    return true;
  }

  function matchesSearch(mod, q) {
    if (!q) return true;
    // 之前只查 name/internalName，界面显示中文标题却搜不到中文标题，等于把译名做成装饰。
    var hay = [mod.name, mod.titleCn, mod.workshopTitle, mod.internalName, mod.author, mod.sourceId, mod.id]
      .join(" ")
      .toLowerCase();
    return hay.indexOf(q) !== -1;
  }

  function visibleMods() {
    var q = state.search.trim().toLowerCase();
    return state.mods.filter(function (m) {
      return matchesSearch(m, q) && matchesFilter(m, state.filter);
    });
  }

  // 名称块：中文标题在上、原文在下。
  // 中文只作对照，绝不取代原文——实测机翻会把 Solarium Saber 译成「日光浴弯刀」，
  // 只显示译文会让用户搜不到、也对不上工坊页面。
  function nameBlock(m) {
    var orig = m.name || m.internalName || "";
    var cn = (m.titleCn || "").trim();
    // 去空白后比较：实测 KawaiiStuff+ / Neki / Optimizebound 这类单词名
    // 机翻会原样返回，若不去空白就会输出两行一模一样的字。
    if (!cn || cn === orig.trim()) {
      return '<span class="mod-name">' + esc(orig) + "</span>";
    }
    return (
      '<span class="mod-name">' +
      '<span class="name-cn">' + esc(cn) + "</span>" +
      '<span class="name-orig">' + esc(orig) + "</span>" +
      "</span>"
    );
  }

  function renderList() {
    var rows = visibleMods();
    var total = state.mods.length;

    el.count.textContent =
      rows.length === total
        ? "共 " + fmtNum(total) + " 个模组"
        : "显示 " + fmtNum(rows.length) + " / " + fmtNum(total);

    if (!rows.length) {
      el.list.innerHTML =
        '<p class="hint" style="padding:16px 12px">没有符合条件的模组。</p>';
      return;
    }

    var html = rows
      .map(function (m) {
        var reqCount = (m.requires || []).length;
        var isDep = isDependencyTarget(m);
        var bits = [];
        if (reqCount) {
          bits.push(
            '<span class="flag"><span class="dot dot-required"></span>依赖 ' +
              reqCount +
              "</span>"
          );
        }
        if (isDep) {
          bits.push(
            '<span class="flag"><span class="dot dot-optional"></span>被依赖</span>'
          );
        }
        var meta =
          '<span class="mod-meta">' +
          esc(m.author || "未知作者") +
          (bits.length ? "" : "") +
          "</span>";
        if (bits.length) {
          meta =
            '<span class="mod-meta">' +
            esc(m.author || "未知作者") +
            '<span class="mod-meta-sep" aria-hidden="true">|</span>' +
            bits.join(" ") +
            "</span>";
        }
        return (
          '<button type="button" class="mod-row' +
          (m.id === state.selectedId ? " is-active" : "") +
          '" data-id="' +
          esc(m.id) +
          '" role="option" aria-selected="' +
          (m.id === state.selectedId) +
          '">' +
          nameBlock(m) +
          meta +
          "</button>"
        );
      })
      .join("");

    el.list.innerHTML = html;
  }

  // ---------------------------------------------------------------- 订阅视图

  // 标签中文名：优先对照表，没有对照的保留原文，不硬翻。
  function tagLabel(t) {
    return TAG_CN[t] || t;
  }

  function subTags(mod) {
    return mod.tags || [];
  }

  // 分组来源 = 数据里实际出现的全部标签并集，不是 Object.keys(TAG_CN)。
  // 这是 E2 的根治：TAG_CN 只负责显示名，标签「有没有、有几个」由数据决定。
  // 依赖 Object.keys(TAG_CN) 的后果实测过：接入 Unturned 后新增的 4 个标签不在表里，
  // 12 个模组既进不了任何组（组键来自表的键），也进不了 __none（它只收 ts.length === 0），
  // 112 个模组里有 12 个在订阅视图完全不可见，只能靠搜索找到。
  // 排序：先在 TAG_CN 里声明过的标签按声明顺序（那是手工排的阅读顺序），
  // 表外标签按模组数降序追加。组数与原写法完全一致，只有排列先后不同。
  function subGroupKeys(mods) {
    var seen = {};
    var counts = {};
    mods.forEach(function (m) {
      subTags(m).forEach(function (t) {
        seen[t] = true;
        counts[t] = (counts[t] || 0) + 1;
      });
    });
    var declared = Object.keys(TAG_CN).filter(function (t) {
      return seen[t];
    });
    var undeclared = Object.keys(seen)
      .filter(function (t) {
        return !Object.prototype.hasOwnProperty.call(TAG_CN, t);
      })
      .sort(function (a, b) {
        return counts[b] - counts[a];
      });
    return declared.concat(undeclared);
  }

  // 实测平均每个模组 2.5 个标签、最多 14 个，单归属会整类消失
  // （Dungeons 10 / Furniture 13 / Planets 5 / Ships 5 / Food 6 / Cheats 7 / Quests 2 都被别的标签盖住）。
  // 「按标签类别排布」的真实语义就是一个模组可以在多个类别下出现，这和工坊本身一致。
  function buildSubGroups() {
    var mods = scopedMods();
    var order = subGroupKeys(mods);
    var buckets = {};
    order.forEach(function (t) {
      buckets[t] = [];
    });
    buckets.__none = [];

    mods.forEach(function (m) {
      var ts = subTags(m);
      if (!ts.length) {
        buckets.__none.push(m);
        return;
      }
      ts.forEach(function (t) {
        if (!buckets[t]) buckets[t] = [];
        buckets[t].push(m);
      });
    });

    // 组按模组数降序，未标注固定最后：大组在前符合「先看占多数的东西」。
    var groups = order
      .map(function (t) {
        return { key: t, label: tagLabel(t), mods: buckets[t] || [] };
      })
      .filter(function (g) {
        return g.mods.length > 0;
      })
      .sort(function (a, b) {
        return b.mods.length - a.mods.length;
      });

    if (buckets.__none.length) {
      groups.push({ key: "__none", label: "未标注标签", mods: buckets.__none, isNone: true });
    }
    return groups;
  }

  // 工坊体系的两个来源。区别只在「文件在哪」，不在「能不能去工坊看」：
  //   steam_workshop    已落地到 steamapps/workshop/content/<appid>/<fileid>
  //   workshop_staging  已订阅、文件在 steamapps/workshop/downloads/<appid>/<fileid>，尚未归入正式目录
  // 两者都来自工坊、都有 sourceId、都能拼出工坊页面 URL。
  // 判据一律用这张表，不再各处硬编码 === "steam_workshop"——那样每加一个来源
  // 都要满文件找一遍判据，漏一处就会让一整批模组在某个视图里消失。
  var WORKSHOP_SOURCE = { steam_workshop: true, workshop_staging: true };

  function isWorkshopSource(mod) {
    return !!WORKSHOP_SOURCE[mod && mod.source];
  }

  // 暂存区模组的措辞：明确「已下载、未归入正式目录」，不说「未安装」「缺失」「下载中」。
  // 判据用 package.sizeBytes 而不是 downloadPresent 或 downloadProgress：
  // 实测 12 个暂存区模组 downloadPresent 全为 true，但其中 865511600 是 0 文件空目录；
  // 11 个 downloadProgress = 0 的模组在磁盘上却有 471MB / 1.9GB / 732MB 的完整内容
  // （它们从没进过 Steam 的安装流水线，BytesDownloaded 从未被写回）。
  // 所以进度与 downloadPresent 都不能用来分措辞，唯一可信的信号是实际体积。
  function stagingEmptyTree(mod) {
    var pkg = mod.package || {};
    return !(Number(pkg.sizeBytes) > 0);
  }

  // 状态项。五类按优先级排，封顶 3 项。
  // 实测分布：0 项 56 / 1 项 33 / 2 项 11 / 3 项 0，所以 3 是天花板不是目标。
  // 「顺序参照全部已解析」「简介无中文」等 79% 触发的项折叠到详情页——写出来是「一切正常」。
  function subStatus(mod) {
    var items = [];

    var req = mod.requires || [];
    var reqMissing = req.filter(function (r) {
      return r.status !== "resolved" && r.status !== "builtin";
    });
    if (reqMissing.length) {
      items.push({ k: "missing", text: "缺少 " + reqMissing.length + " 个必需依赖", warn: true });
    }

    var refs = (mod.loadAfter || []).concat(mod.loadBefore || []).concat(mod.optional || []);
    var refMissing = refs.filter(function (r) {
      return r.status === "not-present";
    });
    // 措辞只声称扫描范围内没找到。「未安装」「缺失依赖」等于声称我们知道它存在于
    // 工坊且未被订阅，这个数据我们没有：workshop.ok 实测 100/100 为 false。
    if (refMissing.length) {
      items.push({ k: "refmiss", text: "参照 " + refMissing.length + " 个模组本机未找到", warn: true });
    }

    var acc = 0;
    var dep = mod.dependents || {};
    ["required", "optional", "loadAfter", "loadBefore"].forEach(function (key) {
      acc += (dep[key] || []).length;
    });
    if (acc) {
      items.push({ k: "acc", text: "被 " + acc + " 个模组参照" });
    }

    // 来源措辞。三分类必须分开写，不能合并成「本机」：
    // 已落地与本机包是两件事，暂存区与已落地又是两件事。
    // 曾经这里写 if (source !== "steam_workshop") → "本机 mods 目录"，
    // 结果 12 个暂存区模组被标成「本机 mods 目录」，而它们的文件其实在 workshop/downloads 里。
    if (mod.source === "workshop_staging") {
      items.push({
        k: "staging",
        text: stagingEmptyTree(mod) ? "暂存区里只有空目录" : "已下载，未归入正式目录",
      });
    } else if (!isWorkshopSource(mod)) {
      items.push({ k: "local", text: "本机 mods 目录" });
    }

    var nm = (mod.name || "") + " " + (mod.workshopTitle || "") + " " + (mod.titleCn || "");
    if (RE_PATCH.test(nm)) {
      items.push({ k: "patch", text: "名称疑似汉化" });
    }

    return items.slice(0, 3);
  }

  // 与 CSS 断点严格对应（styles.css 里 .sub-grid 的四处媒体查询）。
  // 不同步会让「一行」变成 3+1，第二行右侧留空。
  function subColumns() {
    var w = window.innerWidth;
    if (w <= 720) return 1;
    if (w <= 1023) return 2;
    if (w <= 1279) return 3;
    return 4;
  }

  // 工坊页面 URL：判据只看 sourceId，不看 source 的具体值。
  // 暂存区模组（12 个）恰好是最需要跳去 Steam 处理的一批——它们已订阅但没归入正式目录。
  // 不给链接等于把动作藏起来。local 那 1 个（星核汉化用字体）sourceId 为空，自动不渲染。
  function subWorkshopUrl(mod) {
    if (!isWorkshopSource(mod) || !mod.sourceId) return "";
    return "https://steamcommunity.com/sharedfiles/filedetails/?id=" + encodeURIComponent(mod.sourceId);
  }

  function subCard(mod, groupKey) {
    var url = subWorkshopUrl(mod);
    var tags = subTags(mod);
    var openKey = mod.id;
    var tagsOpen = !!state.subTagsOpen[openKey];

    // 标签排布顺序按组内语义：先放当前组的标签，再按原顺序补其余，读者先看到「为什么在这个组」。
    var ordered = tags.slice();
    var gi = ordered.indexOf(groupKey);
    if (gi > 0) {
      ordered.splice(gi, 1);
      ordered.unshift(groupKey);
    }

    var TAG_LIMIT = 3;
    var shownTags = tagsOpen ? ordered : ordered.slice(0, TAG_LIMIT);
    var restTags = ordered.length - shownTags.length;

    var tagHtml = shownTags
      .map(function (t) {
        return '<span class="sub-tag">' + esc(tagLabel(t)) + "</span>";
      })
      .join("");

    // 超出用带真实数字的文字入口，不用省略号、不用 +N 计数签：
    // 数字能核对有没有漏看，省略号不能。
    if (restTags > 0) {
      tagHtml +=
        '<button type="button" class="sub-tag-more" data-moret="' +
        esc(openKey) +
        '">其余 ' +
        restTags +
        " 个</button>";
    } else if (tagsOpen && ordered.length > TAG_LIMIT) {
      tagHtml +=
        '<button type="button" class="sub-tag-more" data-moret="' +
        esc(openKey) +
        '">收起</button>';
    }

    var tagRow = tags.length ? '<div class="sub-tags">' + tagHtml + "</div>" : "";

    var st = subStatus(mod);
    var statusHtml = st.length
      ? '<div class="sub-status">' +
        st
          .map(function (s) {
            return '<span class="sub-status-item' + (s.warn ? " is-warn" : "") + '">' + esc(s.text) + "</span>";
          })
          .join('<span class="sub-status-sep">·</span>') +
        "</div>"
      : ""; // 零状态整行不渲染。写「无依赖」「一切正常」「—」都是废话备注。

    // 封面：实测 99 张比例 0.62–2.18（中位 1.00，78 张在 0.90–1.20）。
    // 固定 16:9 + cover 会把 0.62 的竖图裁掉 65%，那是把「省略号」从文字挪到图上。
    // 用 1:1 框 + contain + 留白板，任何比例都不丢内容。
    // onerror 回退放在 renderSub 末尾用事件委托统一处理（见该函数尾部注释）：
    // CDN 断网或图片 404 时不要让用户看到一个空灰框——空框读起来像「这张卡坏了」，
    // 而实际只是没取到图。回退成与无图模组同一句「无封面」。
    var media = mod.previewUrl
      ? '<img src="' + esc(mod.previewUrl) + '" alt="" loading="lazy" decoding="async" />'
      : '<span class="sub-media-none">无封面</span>';

    var orig = mod.name || mod.internalName || "";
    var cn = (mod.titleCn || "").trim();
    // 只有中文名一种写法时，名称按钮里只有一个 20px 线盒，热区就是 20px——低于 24px 门槛。
    // 实测 32 张卡里 2 张如此（羽族中文 Avali / 土星人汉化补丁），其余因多一行原文副行有 41px。
    // 用 is-short 给这形态补 min-height，负外边距把多出的高度从流里收回，视觉零位移。
    var singleName = !cn || cn === orig.trim();
    var nameHtml;
    if (singleName) {
      nameHtml = '<span class="sub-name">' + esc(orig) + "</span>";
    } else {
      nameHtml =
        '<span class="sub-name">' + esc(cn) + "</span>" +
        '<span class="sub-name-orig">' + esc(orig) + "</span>";
    }

    // 工坊外链放文字堆最后一行右对齐：标题行右侧放不下（最长 94 字符），
    // 封面点击语义冲突（图是「看内容」，链是「离开站点」）。
    // 可见的 ↗ 加一个 visually-hidden 的说明：屏幕阅读器用户点完页面不会变，
    // 只有 ↗ 对读屏是无意义的字符，必须有可听的「在新标签页打开」。
    var linkHtml = url
      ? '<div class="sub-foot"><a class="sub-workshop" href="' +
        esc(url) +
        '" target="_blank" rel="noopener">创意工坊 <span aria-hidden="true">↗</span>' +
        '<span class="visually-hidden">（在新标签页打开）</span></a></div>'
      : "";

    return (
      '<article class="sub-card" data-mod="' +
      esc(mod.id) +
      '">' +
      '<div class="sub-media">' +
      media +
      "</div>" +
      '<div class="sub-body">' +
      '<button type="button" class="sub-name-btn' +
      (singleName ? " is-short" : "") +
      '" data-open="' +
      esc(mod.id) +
      '">' +
      nameHtml +
      "</button>" +
      tagRow +
      statusHtml +
      linkHtml +
      "</div>" +
      "</article>"
    );
  }

  // 游戏维度：先在数据里把当前游戏的模组过滤出来，后面所有分组、计数都基于它。
  // 为什么不做成 <select>：25 项导航 + 3 项游戏，两个下拉叠在一起时
  // 用户不知道自己看到的计数是哪个游戏的；横排 3 个目标的信息量一屏可读，
  // 且与 tags 导航形态一致（同为文字 + 下划线），靠位置区分层级而不是靠控件形态。
  // 数量来源是 atlas.games（数据层已给出 id/label/modCount/requiredCount/softCount），
  // 不写死在 HTML 里——加游戏时数据层改一处即可。
  function gameList() {
    var g = (state.atlas && state.atlas.games) || [];
    return g.filter(function (x) {
      return x && x.id;
    });
  }

  // 当前游戏下的模组集合。所有订阅视图的计数、分组、卡片都从这里取。
  function scopedMods() {
    if (state.subGame === "all") return state.mods;
    return state.mods.filter(function (m) {
      return m.game === state.subGame;
    });
  }

  function renderSubGame() {
    var games = gameList();
    // 只有一个游戏时不出这一层：单选项的分层等于装饰。
    if (!el.subGame) return;
    if (games.length < 2) {
      el.subGame.innerHTML = "";
      return;
    }
    var total = state.mods.length;
    var items = [
      '<button type="button" class="sub-game-item' +
        (state.subGame === "all" ? " is-active" : "") +
        '" data-gm="all"' +
        (state.subGame === "all" ? ' aria-current="true"' : "") +
        ">全部游戏 <span class=\"sub-game-num\">" +
        fmtNum(total) +
        "</span></button>",
    ];
    games.forEach(function (g) {
      var n = g.modCount || 0;
      items.push(
        '<button type="button" class="sub-game-item' +
          (state.subGame === g.id ? " is-active" : "") +
          '" data-gm="' +
          esc(g.id) +
          '"' +
          (state.subGame === g.id ? ' aria-current="true"' : "") +
          ">" +
          esc(g.label || g.id) +
          ' <span class="sub-game-num">' +
          fmtNum(n) +
          "</span></button>"
      );
    });
    el.subGame.innerHTML = items.join("");
  }

  function renderSubNav(groups, total) {
    // 窄屏用下拉，不用横排按钮。
    // 实测 360 宽下 25 项折成 8 行、占 330px，把首卡顶到 615px——
    // 768 高的手机上一张完整卡都看不到（首屏 0 张）。
    // 下拉只占 44px，省下 286px，首屏从 0 张回到 2 张。
    // 断点 720 与《点击目标规范》第 19 条一致；按钮仍保留给 ≥721px，
    // 因为那个宽度下 25 项是 2–4 行、横排还看得出类目分布。
    var narrow = window.innerWidth <= 720;
    if (narrow) {
      var opts = [
        '<option value="all"' +
          (state.subGroup === "all" ? " selected" : "") +
          ">全部 " +
          fmtNum(total) +
          "</option>",
      ];
      groups.forEach(function (g) {
        opts.push(
          '<option value="' +
            esc(g.key) +
            '"' +
            (state.subGroup === g.key ? " selected" : "") +
            ">" +
            esc(g.label) +
            " " +
            g.mods.length +
            "</option>"
        );
      });
      el.subNav.innerHTML =
        '<select class="sub-nav-select" id="sub-nav-select" aria-label="按标签分类">' +
        opts.join("") +
        "</select>";
      return;
    }

    var items = [
      '<button type="button" class="sub-nav-item' +
        (state.subGroup === "all" ? " is-active" : "") +
        '" data-g="all">全部 <span class="sub-nav-num">' +
        fmtNum(total) +
        "</span></button>",
    ];
    groups.forEach(function (g) {
      // 组头计数写「服装 27」，不写「27 个」：省字，且用等宽数字对齐。
      items.push(
        '<button type="button" class="sub-nav-item' +
          (state.subGroup === g.key ? " is-active" : "") +
          '" data-g="' +
          esc(g.key) +
          '">' +
          esc(g.label) +
          ' <span class="sub-nav-num">' +
          g.mods.length +
          "</span></button>"
      );
    });
    el.subNav.innerHTML = items.join("");
  }

  // 顶部口径句：每个数字都能复算，且必须保留最后一句。
  // 出边非空 39、入边非空 19、交集 10 → 合计 48，两侧皆无 52。
  // 不能写成「没有依赖」：mentionsDepsInText 有 34 个模组，那句话会让 34 个变成错信息。
  // 首屏口径句：一行，零项省略。
  // 原文是 5 句话、3 行 66px，比整个游戏切换层还高，却每屏都占着——
  // 用户明确要求过不要废话备注，虽然这些不是废话，但常驻 5 句观感接近。
  // 现在压到一行摘要，全文收进「统计口径」入口，想看的人点开仍有完整依据。
  // 取舍：只保留「有多少、来自哪里」与两个异常信号（未找到的引用、必需依赖）。
  // 「顺序参照全部已找到」「被参照」这类正向项省掉——它们几乎恒为全量，
  // 写在首屏不提供判断价值；完整数字在展开后与详情页都有。
  function subScopeText() {
    var d = scopeCounts();
    if (!d.total) return "";
    var parts = [];
    if (d.ws) parts.push(d.ws + " 已归入");
    if (d.staging) parts.push(d.staging + " 待归入");
    // 措辞选「自装」而不是「本机」：实测两者自然宽完全相同（294px / 34 字符），
    // 但「1 本机」读不出它指的是什么，「1 自装」能独立看懂是「自己装、没走订阅」。
    // 不用「本地安装」：那一个多 2 字、宽 320px，会让 414 档重新出省略号。
    if (d.local) parts.push(d.local + " 自装");
    // 「N 个有必需依赖」这一组不放进摘要：实测 2/112 = 1.8%，低于 5% 的可见门槛，
    // 多数机器上恒为 0、白占一句。它仍在展开后的全文里（subScopeFullText），
    // 想看的人点「统计口径」就有。
    // 分隔符统一用「 · 」而不是前面「，」后面「，」混排：
    // 实测 4 组含必需依赖是 33 字符 / 286.4px，3 组是 29 字符 / 269.5px，
    // 统一后 480 档（可用宽 376px）不出省略号。
    var tail = [];
    if (d.refMiss) tail.push(d.refMiss + " 处引用未找到");
    var head = parts.join(" · ");
    if (!tail.length) return head;
    return (head ? head + " · " : "") + tail.join(" · ");
  }

  // 统计口径全文。数字与首屏同源，只是把「0 项」也写出来并补上免责说明。
  function subScopeFullText() {
    var d = scopeCounts();
    if (!d.total) return "";
    return (
      d.ws +
      " 个已归入正式工坊目录，" +
      d.staging +
      " 个已订阅、文件在暂存区待归入，" +
      d.local +
      " 个来自本机 mods 目录。" +
      d.refMiss +
      " 个引用了本机未找到的模组，" +
      d.reqOk +
      " 个声明了必需依赖，" +
      d.allResolved +
      " 个的顺序参照全部在本机已找到，" +
      d.acc +
      " 个被其他模组参照。其余 " +
      d.neither +
      " 个在它们自身与「谁参照它」两个方向上都没有关系声明——这不表示它们没有依赖，只表示作者没把这些内容写进 metadata。"
    );
  }

  function scopeCounts() {
    // 口径句跟随当前游戏：选了 Unturned 时若仍说「112 个模组」，
    // 下面导航却只有 3 个类目，两个数字对不上，读的人会以为是数据错了。
    var mods = scopedMods();
    var ws = 0;
    var staging = 0;
    var local = 0;
    var refMiss = 0;
    var reqOk = 0;
    var allResolved = 0;
    var acc = 0;
    var neither = 0;

    mods.forEach(function (m) {
      // 三分类，不合并。原来只分两类的后果：12 个暂存区模组被算进「本机 mods 目录」，
      // 而它们的文件在 workshop/downloads 里，这句话是错的。
      if (m.source === "workshop_staging") staging += 1;
      else if (isWorkshopSource(m)) ws += 1;
      else local += 1;

      var outs = (m.requires || [])
        .concat(m.loadAfter || [])
        .concat(m.loadBefore || [])
        .concat(m.optional || []);
      var ins = 0;
      var d = m.dependents || {};
      ["required", "optional", "loadAfter", "loadBefore"].forEach(function (k) {
        ins += (d[k] || []).length;
      });

      if (
        outs.some(function (r) {
          return r.status === "not-present";
        })
      ) {
        refMiss += 1;
      }
      if (
        (m.requires || []).some(function (r) {
          return r.status === "resolved" || r.status === "builtin";
        })
      ) {
        reqOk += 1;
      }
      var la = (m.loadAfter || []).concat(m.loadBefore || []);
      if (
        la.length &&
        la.every(function (r) {
          return r.status === "resolved";
        })
      ) {
        allResolved += 1;
      }
      if (ins) acc += 1;
      if (!outs.length && !ins) neither += 1;
    });

    return {
      total: mods.length,
      ws: ws,
      staging: staging,
      local: local,
      refMiss: refMiss,
      reqOk: reqOk,
      allResolved: allResolved,
      acc: acc,
      neither: neither,
    };
  }

  function renderSub() {
    var scoped = scopedMods();
    var groups = buildSubGroups();
    var q = state.subSearch.trim().toLowerCase();

    el.subScope.textContent = subScopeText();
    if (el.subScopeFull) {
      el.subScopeFull.textContent = subScopeFullText();
      el.subScopeFull.hidden = !state.scopeOpen;
    }
    if (el.subScopeMore) {
      el.subScopeMore.setAttribute("aria-expanded", state.scopeOpen ? "true" : "false");
      el.subScopeMore.textContent = state.scopeOpen ? "收起" : "统计口径";
    }
    renderSubGame();

    if (q) {
      // 搜索非空即取消分组，变单列表：几个命中散进 20 段里没法用。
      // 搜索范围跟随当前游戏：选了 Unturned 就只在 12 个里搜，
      // 否则「全部游戏」下的命中数会和导航计数对不上。
      var hits = scoped.filter(function (m) {
        return matchesSearch(m, q);
      });
      el.subCount.textContent =
        "命中 " + fmtNum(hits.length) + " / " + fmtNum(scoped.length) + " 个模组";
      el.subNav.innerHTML =
        '<span class="sub-nav-hint">搜索时不分标签类别，直接列全部命中</span>';
      el.subGroups.innerHTML =
        '<div class="sub-grid">' +
        hits
          .map(function (m) {
            return subCard(m, "");
          })
          .join("") +
        "</div>" +
        (hits.length ? "" : '<p class="sub-empty">没有符合条件的模组。</p>');
      return;
    }

    // 口径句里的类目数用 groups.length，它现在由数据决定。
    // 但 groups.length 含「未标注标签」组，而它不是一个标签类目，所以分开算：
    // 23 个真实标签类目 + 1 个未标注组 = 24 个组。
    // 原来的写法写 groups.length，而 groups.length 恒为 19（因为组来源是 TAG_CN 的键），
    // 与数据里实际的 23 个类目不符，这句话是错的。
    var tagCatCount = groups.filter(function (g) {
      return !g.isNone;
    }).length;
    el.subCount.textContent =
      "共 " +
      fmtNum(scoped.length) +
      " 个模组，" +
      tagCatCount +
      " 个标签类目" +
      (groups.length > tagCatCount ? "，另 " + (groups.length - tagCatCount) + " 组未标注" : "");

    renderSubNav(groups, scoped.length);

    var visible = state.subGroup === "all"
      ? groups
      : groups.filter(function (g) {
          return g.key === state.subGroup;
        });

    // 每次重绘前清空去重台账，否则第二轮会认为全都看过了。
    state.subSeen = {};

    // 默认展开阈值不能写死 15。
    // 15 是从 Starbound 那 100 个模组的分布标出来的：那批数据 19 个类目里有 6 个 ≥15。
    // Unturned 只有 12 个模组、四个类目是 12/8/8/1，一个都够不到 15——
    // 实测切到 Unturned 后四个组全部折叠，整屏 0 张卡，用户以为「这个游戏没内容」。
    // 改成随当前游戏的模组总量缩放，并以一行宽度为下限：
    //   总量 ≥30（Starbound 100 / 全部 112）→ 仍是 15，原有分布与首屏表现一字不变
    //   总量 12（Unturned）→ 阈值 6，12/8/8 三个组展开，1 个的组仍折叠（它自己那行只放 1 张，不值得占一行）
    var openThreshold = Math.min(15, Math.max(subColumns(), Math.ceil(scoped.length / 2)));

    var html = visible.map(function (g) {
      // 折叠策略按组大小自动决定，不需要用户设置：够阈值默认展开一行，不够只显示组头。
      // 一行 = 4 张（宽屏）。取一行而不是两行是实测结论：两行（8 张）会让首屏
      // 出现 71 张卡、6.6 屏，且跨组重复 20 张（28%）——同屏看到同一模组两次，
      // 比看不到更让人怀疑数据。一行 4 张时首屏 4 组 × 4 张，重复降到 6 张。
      var open =
        state.subGroup !== "all"
          ? true
          : state.subOpen[g.key] !== undefined
          ? state.subOpen[g.key]
          : g.mods.length >= openThreshold;

      // 同屏去重：多归属下同一模组会出现在多个组里（实测 100 个模组膨胀成 265 条）。
      // 「全部」视图里前面组已经展示过的，后面的组默认不再重复展示，
      // 但仍计入组内总数——组头写 27 就是 27，只是默认那行里排除了已出现过的。
      // 这样做的好处是首屏每一张卡都是新信息；想看完整某组时点进该组即可全量展开。
      var modsForGroup = g.mods;
      if (state.subGroup === "all" && !state.subExpand[g.key]) {
        var fresh = g.mods.filter(function (m) {
          return !state.subSeen[m.id];
        });
        // 去重不能把组掏空。小组（≤ 一行）里的模组若都已在前面组出现过，
        // 过滤后剩 0 张，用户点「展开」看到的是空白——实测 Unturned 的
        // 「刷怪点」「本地化」各只有 1 个模组，且都被「素材」组先展示，
        // 展开即空组。这种情况下退回原列表：宁可同屏重复一次，
        // 也不能让一个显示着「1」的组点开是空的。
        modsForGroup = fresh.length ? fresh : g.mods;
      }

      // 展开一行，行宽随断点变：4 列放 4 张、3 列放 3 张……
      // 固定写 4 时，3 列会把 4 张折成 3+1，第二行右侧空出一大片。
      // 用 CSS 断点同步的常量，保证「刚好一行」。
      var perRow = subColumns();
      var cap = state.subExpand[g.key] ? modsForGroup.length : perRow;
      var shown = open ? modsForGroup.slice(0, cap) : [];
      var rest = g.mods.length - shown.length;

      // 只在「全部」视图记录已展示，且只记录真正渲染出来的，
      // 否则被折叠的组会把名额占掉，后面的组一张都放不出来。
      if (state.subGroup === "all" && open) {
        shown.forEach(function (m) {
          state.subSeen[m.id] = true;
        });
      }

      var body = "";
      if (open) {
        body =
          '<div class="sub-grid">' +
          shown
            .map(function (m) {
              return subCard(m, g.isNone ? "" : g.key);
            })
            .join("") +
          "</div>" +
          (rest > 0
            ? '<button type="button" class="sub-more" data-moreg="' +
              esc(g.key) +
              '">展开本组其余 ' +
              rest +
              " 个</button>"
            : "");
      }

      return (
        '<section class="sub-group" id="g-' +
        esc(g.key) +
        '">' +
        '<div class="sub-group-head">' +
        '<button type="button" class="sub-group-btn" data-toggle="' +
        esc(g.key) +
        '" aria-expanded="' +
        open +
        '">' +
        '<span class="sub-group-name">' +
        esc(g.label) +
        "</span>" +
        '<span class="sub-group-num">' +
        g.mods.length +
        "</span>" +
        '<span class="sub-group-caret" aria-hidden="true">' +
        (open ? "收起" : "展开") +
        "</span>" +
        "</button>" +
        (g.isNone
          ? '<p class="sub-group-hint">本机包内与工坊页面都没有标签。不按名称猜补类别。</p>'
          : "") +
        "</div>" +
        body +
        "</section>"
      );
    });

    el.subGroups.innerHTML = html.join("") || '<p class="sub-empty">没有可显示的模组。</p>';
  }

  // ---------------------------------------------------------------- 详情

  function stateLabel(status) {
    var map = {
      resolved: "已安装",
      missing: "本机未找到（必需）",
      ambiguous: "名称有歧义",
      "not-present": "本机未找到",
      builtin: "游戏本体",
      external: "外部内容",
      "workshop-declared": "工坊页面声明",
    };
    return map[status] || status || "";
  }

  function stateDotClass(status) {
    if (status === "missing") return "dot-missing";
    if (status === "ambiguous") return "dot-ambiguous";
    if (status === "resolved") return "dot-optional";
    return "dot-required";
  }

  // 关系行：整行作为一个可点目标。
  // 原实现里只有「名称」是 <button class="rel-name">（20.8px 高、padding 0），
  // 鼠标要瞄、触屏点不到（WCAG 2.5.8 的 24px 都不够），而整行 48px 的热区是现成的。
  // 行内只有「名称 + 证据字段 + 状态词」三样东西，全部描述同一个目标，
  // 没有第二个交互目标，所以把整行做成按钮不会产生嵌套交互或动作冲突。
  // 可点的才包成 <button>；不可点（目标不在本库）保持 <li> 里的静态结构。
  function relRow(item, opts) {
    opts = opts || {};
    var name = item.targetTitle || item.ref || item.name || item.id;
    var targetId = item.targetId || item.id;
    var evidence = item.sourceField ? esc(item.sourceField) : "";
    var status = item.status || "";
    var stateTxt = stateLabel(status);

    var clickable = opts.clickable !== false && targetId && state.byId[targetId];
    // 可点的名称用强调色（它是动作），不可点的保持次级色（它是信息）。
    var nameHtml =
      '<span class="rel-name ' + (clickable ? "rel-name-link" : "rel-name-static") + '">' +
      esc(name) +
      "</span>";

    var inner =
      '<span class="rel-main">' +
      nameHtml +
      (evidence ? '<span class="rel-evidence">' + evidence + "</span>" : "") +
      "</span>" +
      (stateTxt
        ? '<span class="rel-state"><span class="dot ' +
          stateDotClass(status) +
          '"></span>' +
          esc(stateTxt) +
          "</span>"
        : "");

    if (clickable) {
      return (
        '<li class="rel-row">' +
        '<button type="button" class="rel-row-btn" data-goto="' +
        esc(targetId) +
        '">' +
        inner +
        "</button>" +
        "</li>"
      );
    }
    return '<li class="rel-row"><div class="rel-row-inner">' + inner + "</div></li>";
  }

  // 扇出保护：实测 Race Traits 有 236 条加载顺序声明，全铺开会把「必需依赖」淹掉。
  // 折叠内容但不折叠事实——折叠按钮上永远带数字。
  var COLLAPSE_LIMIT = 10;

  function relSection(title, items, opts) {
    if (!items || !items.length) return "";

    var shown = items;
    var collapsed = "";
    if (items.length > COLLAPSE_LIMIT) {
      shown = items.slice(0, COLLAPSE_LIMIT);
      var rest = items.slice(COLLAPSE_LIMIT);
      collapsed =
        '<ul class="rel-list is-hidden" id="rel-rest-' +
        esc(title.replace(/\W/g, "")) +
        '">' +
        rest
          .map(function (it) {
            return relRow(it, opts);
          })
          .join("") +
        "</ul>" +
        '<button type="button" class="btn btn-quiet btn-sm" data-more="' +
        esc(title.replace(/\W/g, "")) +
        '">展开其余 ' +
        rest.length +
        " 项</button>";
    }

    return (
      '<div class="section">' +
      '<div class="section-head">' +
      '<h2 class="section-title">' +
      esc(title) +
      "</h2>" +
      '<span class="section-note">' + items.length + " 项</span>" +
      "</div>" +
      // 小节说明只在该语义容易被误读时给（如 includes），不是每节都加废话
      (opts && opts.note ? '<p class="section-hint">' + esc(opts.note) + "</p>" : "") +
      '<ul class="rel-list">' +
      shown
        .map(function (it) {
          return relRow(it, opts);
        })
        .join("") +
      "</ul>" +
      collapsed +
      "</div>"
    );
  }

  function abstractSection(mod) {
    var original = mod.descriptionClean || "";
    if (!original) {
      return (
        '<div class="section">' +
        '<div class="section-head"><h2 class="section-title">简介</h2></div>' +
        '<p class="hint">该模组没有提供简介。</p>' +
        "</div>"
      );
    }

    var isZh = hasChinese(original);
    var translated = state.translated[mod.id];
    var showText = isZh ? original : translated && translated.text ? translated.text : original;
    var long = showText.length > 600;

    var toolbar = "";
    if (!isZh) {
      toolbar = '<div class="abstract-toolbar">';
      if (translated && translated.text) {
        toolbar +=
          '<button type="button" class="btn btn-sm" data-abstract="origin">看原文</button>';
        toolbar +=
          '<button type="button" class="btn btn-sm" data-abstract="trans">看译文</button>';
      } else {
        toolbar +=
          '<button type="button" class="btn btn-sm" data-abstract="translate"' +
          (state.translating ? " disabled" : "") +
          ">" +
          (state.translating ? "翻译中…" : "翻译简介") +
          "</button>";
      }
      toolbar += "</div>";
    }

    var originNote = "";
    if (isZh) {
      originNote = '<p class="abstract-origin">原文为中文</p>';
    } else if (translated && translated.text) {
      originNote =
        '<p class="abstract-origin">' +
        esc(translated.engine === "mymemory" ? "机器翻译，仅供参考" : translated.note || "机器翻译") +
        "</p>";
    } else {
      originNote = '<p class="abstract-origin">原文为外文，可直接翻译</p>';
    }

    // 详情页外链。判据与 subWorkshopUrl() 一致（只看是否工坊体系 + 有 sourceId），
    // 所以 111 个（99 已落地 + 12 暂存区）都有链接；local 那 1 个 sourceId 为空，自动不渲染。
    // 暂存区模组尤其需要这条：它们是唯一需要跳去 Steam 处理「已订阅但没归入正式目录」的一批。
    // 行内 style 移入样式表（.link-ext 所在的 <p> 改用 .link-ext-row 类）：
    // 行内样式会让统一改尺寸时漏掉这一处。
    var url = subWorkshopUrl(mod);
    var wsLink = "";
    if (url) {
      wsLink =
        '<p class="link-ext-row"><a class="link-ext" target="_blank" rel="noopener" href="' +
        esc(url) +
        '">在创意工坊查看<span class="visually-hidden">（在新标签页打开）</span></a></p>';
    }

    return (
      '<div class="section">' +
      '<div class="section-head"><h2 class="section-title">简介</h2>' +
      (long ? '<span class="section-note">较长</span>' : "") +
      "</div>" +
      toolbar +
      '<div class="abstract-body' +
      (long ? " is-clipped" : "") +
      '" id="abstract-body">' +
      esc(showText) +
      "</div>" +
      (long
        ? '<button type="button" class="btn btn-quiet btn-sm" data-abstract="expand" style="margin-top:6px">展开全文</button>'
        : "") +
      originNote +
      wsLink +
      "</div>"
    );
  }

  // 详情页标题：中文大标题 + 原文小字对照。
  // 原文用等宽字体和次级色，确保「能对上工坊页面」这件事不被翻译覆盖。
  function titleBlock(mod) {
    var orig = mod.name || mod.internalName || "";
    var cn = (mod.titleCn || "").trim();
    if (!cn || cn === orig.trim()) {
      return '<h1 class="detail-title">' + esc(orig) + "</h1>";
    }
    return (
      '<h1 class="detail-title">' + esc(cn) + "</h1>" +
      '<p class="detail-orig">' + esc(orig) + "</p>"
    );
  }

  // ---------------------------------------------------------------- 关系图
  //
  // 只用一层辐射，不画全库大图。实测依据：
  //   · 52/100 个模组出入边全空，全库图会有半个空盘子；
  //   · Race Traits 单模组 236 条出边，画出来是一团黑线；
  //   · 没有互指环（双向边数 0），单层布局不会画出回旋箭头。
  // 所以：只画「以当前模组为中心、左右各一层」的邻域，超量就退回文本列表。
  // 阈值按真实数据校准：出边规模实测为 236（Race Traits）、32（Project Redemption）、
  // 17、17、10…，其余都在 10 以下。上限定 24 让 17 这类正常规模照常出图，
  // 只把 32 与 236 这种病态扇出降级成文本——24 行 × 26px ≈ 650px，仍在一屏内可读。
  var GRAPH_MAX_PER_SIDE = 24;

  function buildGraph(mod) {
    var out = [];
    (mod.requires || []).forEach(function (r) { out.push({ item: r, kind: "required" }); });
    (mod.loadAfter || []).forEach(function (r) { out.push({ item: r, kind: "loadAfter" }); });
    (mod.loadBefore || []).forEach(function (r) { out.push({ item: r, kind: "loadAfter" }); });
    (mod.optional || []).forEach(function (r) { out.push({ item: r, kind: "optional" }); });

    var inn = [];
    var dep = mod.dependents || {};
    (dep.required || []).forEach(function (d) { inn.push({ item: d, kind: "required" }); });
    (dep.loadAfter || []).forEach(function (d) { inn.push({ item: d, kind: "loadAfter" }); });
    (dep.loadBefore || []).forEach(function (d) { inn.push({ item: d, kind: "loadAfter" }); });
    (dep.optional || []).forEach(function (d) { inn.push({ item: d, kind: "optional" }); });

    return { out: out, in: inn };
  }

  function graphSection(mod) {
    var g = buildGraph(mod);
    var outN = g.out.length;
    var inN = g.in.length;

    // 两侧都空就不出图。空图是最典型的「假装有内容」，
    // 而且这批模组真正的信息是「没有声明」，用一句实话更准。
    if (!outN && !inN) return "";

    var dense = outN > GRAPH_MAX_PER_SIDE || inN > GRAPH_MAX_PER_SIDE;

    var legend =
      '<div class="graph-legend">' +
      '<span class="lg"><span class="lg-line lg-required"></span>必需</span>' +
      '<span class="lg"><span class="lg-line lg-load"></span>顺序参照</span>' +
      '<span class="lg"><span class="lg-line lg-optional"></span>可选</span>' +
      "</div>";

    if (dense) {
      // 超量时只给数字与入口，不去渲染无法辨认的线团
      return (
        '<section class="section graph-block">' +
        '<h2 class="section-title">关系图</h2>' +
        '<p class="graph-too-many">' +
        "它左边有 " + fmtNum(outN) + " 条、右边有 " + fmtNum(inN) + " 条关系，画成图会糊成一团，" +
        "因此只给清单。" +
        "</p>" + legend +
        "</section>"
      );
    }

    // 布局：左列节点 ── 竖脊 ── 右列节点，边一律水平直连。
    // 三种画法都被实测否掉：
    //   · 所有边汇聚到中心一点 —— 17 条边挤成一团黑，中心标签被糊住；
    //   · 折线绕到中轴再竖直汇入 —— 竖脊上叠出十几段重合线，看不出谁连谁；
    //   · 中心标签放在行中间 —— 17 行是奇数，中心必与某一行重合，标签压住节点。
    // 最终：标签提到顶部作表头，边纯水平，零交叉、零遮挡。
    // 几何常量：字号 11 → 13（节点标签）、12 → 14（中心表头）后必须同步抬高，
    // 否则文字压框、行间挤。四个值一起动，漏一个就会溢出。
    //   nodeH 20 → 24  节点框高，24px 同时让节点可点高度达 WCAG 2.5.8 的 24px
    //   ROW_H 26 → 30  行距，要留出 nodeH 的 24 + 上下 6 的呼吸
    //   HEAD_H 26 → 30 表头区，要装下 14px/600 的中心名
    //   PAD 8 → 10     画布上下留白
    //
    // —— 字号三档（v1.8）带来的改动 ——
    // 上面这套值是按 13/14px 硬算的。medium/large 档把 .g-text 抬到 14/15、
    // .g-head-center 抬到 15/16 之后，硬编码会让文字压在框上、基线偏下。
    // 所以字号改为运行时从 CSS 读（读真值，不复制一份常数），
    // 其余几何按「字号与基础字号的比例」等比抬：
    //   字 13 → 14（+7.7%）：框高 24 → 26、ROW_H 30 → 32、HEAD_H 30 → 32
    // 基线 y 也不再写死 +17，改成「框高的一半 + 字号的 0.36 倍」，
    // 这一项是按 CJK 字形重心实测的（13px 时等价于原来的 +17）。
    var nodeFs = readVarPx(".g-text", "--fs-meta", 13);
    var headFs = readVarPx(".g-head-center", "--fs-body", 14);
    var gRatio = nodeFs / 13;
    var ROW_H = Math.round(30 * gRatio);
    var HEAD_H = Math.round(30 * gRatio);
    var PAD = 10;
    var rows = Math.max(outN, inN, 1);
    var H = HEAD_H + rows * ROW_H + PAD * 2;
    var W = 660;

    var nodeW = 224;
    var nodeH = Math.round(24 * gRatio);
    var leftX = 70;
    var rightX = W - 70 - nodeW;
    var spineX = W / 2;

    var parts = [];

    // 按宽度截断，系数来自浏览器实测而非估算：
    // "FrackinUniverse"(15 字符) 在 11px 下实测 81px → 半角约 5.4px/字；
    // 早先按 6.05px 估，导致明明装得下也被截断。
    function fitLabel(text, boxW, fontSize, isBold) {
      var halfW = fontSize * (isBold ? 0.53 : 0.49);
      var fullW = fontSize * 1.0;
      var budget = boxW - 4;
      var used = 0;
      var out = "";
      for (var k = 0; k < text.length; k++) {
        var ch = text.charAt(k);
        var w = /[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]/.test(ch) ? fullW : halfW;
        if (used + w > budget) return out.slice(0, Math.max(1, out.length - 1)) + "…";
        used += w;
        out += ch;
      }
      return out;
    }

    // 两侧各自垂直居中：左侧 17 条、右侧 4 条时若都从顶开始，
    // 右侧会在中间留出一大片空档，看图的人会以为右边「少了一半」。
    var leftTop = HEAD_H + ((rows - outN) * ROW_H) / 2;
    var rightTop = HEAD_H + ((rows - inN) * ROW_H) / 2;

    // 竖脊覆盖范围：从两侧较高那列的顶排，到较低那列的底排。
    // 上限受画布高约束，超出会把线条画到画布外面。
    var colTop = Math.min(leftTop, rightTop);
    var colBot = Math.max(leftTop, rightTop) + (Math.max(outN, inN) - 1) * ROW_H;
    var topY = colTop + nodeH / 2;
    var botY = Math.min(colBot + nodeH / 2 + 6, H - PAD);
    parts.push(
      '<line x1="' + spineX + '" y1="' + topY + '" x2="' + spineX + '" y2="' + botY + '" class="g-spine" />'
    );

    function sideNodes(list, side, startY) {
      list.forEach(function (entry, i) {
        var y = startY + i * ROW_H + (ROW_H - nodeH) / 2;
        var x = side === "left" ? leftX : rightX;
        var kind = entry.kind;
        var my = y + nodeH / 2;
        var fromX = side === "left" ? x + nodeW : x;

        parts.push(
          '<line x1="' + fromX + '" y1="' + my + '" x2="' + spineX + '" y2="' + my +
          '" class="g-edge g-' + kind + '" />'
        );

        var raw = entry.item.targetTitle || entry.item.ref || entry.item.name || entry.item.id || "";
        // 传满宽，fitLabel 内部已留 4px 内边距；再额外扣会把装得下的名字也截掉。
        // 字号必须与 CSS 的 .g-text 一致，否则截断算出的字数比实际能放下的少——
        // 所以传运行时读到的 nodeFs，不写常数 13（字号三档下那等于算错）。
        var label = fitLabel(raw, nodeW, nodeFs);

        parts.push(
          '<g class="g-node">' +
          (entry.item.targetId && state.byId[entry.item.targetId]
            ? '<rect x="' + x + '" y="' + y + '" width="' + nodeW + '" height="' + nodeH +
              '" rx="3" class="g-box g-box-link" data-goto="' + esc(entry.item.targetId) + '" />'
            : '<rect x="' + x + '" y="' + y + '" width="' + nodeW + '" height="' + nodeH +
              '" rx="3" class="g-box" />') +
        // 基线：原来是写死的 +17（按 24px 框、13px 字算出来的）。
        // 框高随字号档变成 26 时这个值就偏上了，改成「框心 + 字号重心」：
        //   24/2 + 13×0.38 = 16.94 ≈ 17（与旧值等价）
        //   26/2 + 14×0.38 = 18.32 → 18
        // CJK 的字面重心在 em 框偏下，0.38 是实测值（把「量」「图」这类
        // 上下结构字放进 24px 框里试出来的），换成 0.5 会让文字整体下沉。 */
          '<text x="' + (x + nodeW / 2) + '" y="' + (y + Math.round(nodeH / 2 + nodeFs * 0.38)) + '" class="g-text" text-anchor="middle">' +
          esc(label) + "</text>" +
          "</g>"
        );
      });
    }

    sideNodes(g.out, "left", leftTop);
    sideNodes(g.in, "right", rightTop);

    // 中心标题作表头：位于顶部，永远不会压到节点。字号须与 .g-head-center 一致，
    // 同样读运行时值（headFs），不写死 14。
    var centerName = fitLabel(mod.titleCn || mod.name || mod.internalName || "", 160, headFs);

    // 表头基线：原来写死 PAD + 12（按 12px 的 .g-side 算的）。
    // 字号档抬到 15/16 后这个基线会让文字往上顶出画布，
    // 改成「留白 + 半个字号 + 重心偏移」，13px 时仍是 10+12=22 附近的旧观感。
    var headY = PAD + Math.round(12 * (nodeFs / 13));

    var head =
      '<text x="' + leftX + '" y="' + headY + '" class="g-side" text-anchor="start">它依赖（' + outN + "）</text>" +
      '<text x="' + (rightX + nodeW) + '" y="' + headY + '" class="g-side" text-anchor="end">依赖它（' + inN + "）</text>" +
      // 中心表头只用 .g-head-center，不再叠 .g-side：两个类同时挂上时
      // .g-side 在样式表里位置更靠后，会把 .g-head-center 的 font-size / fill
      // 一起盖掉（实际渲染成 12px/muted 而不是 14px/text）。
      // 语义上 .g-side 是「两侧列标题」，中心名不是其中之一。
      '<text x="' + spineX + '" y="' + headY + '" class="g-head-center" text-anchor="middle">' +
      esc(centerName) + "</text>";

    return (
      '<section class="section graph-block">' +
      '<h2 class="section-title">关系图</h2>' +
      '<div class="graph-scroll">' +
      '<svg viewBox="0 0 ' + W + " " + H + '" class="graph-svg" role="img" ' +
      'aria-label="依赖关系图：左侧是它依赖的模组，右侧是依赖它的模组">' +
      head + parts.join("") +
      "</svg></div>" + legend +
      "</section>"
    );
  }

  function renderDetail() {
    var mod = state.byId[state.selectedId];
    if (!mod) {
      el.main.innerHTML =
        '<div class="empty"><p class="empty-title">未选择模组</p><p class="empty-hint">从左侧列表选择一个模组。</p></div>';
      return;
    }

    var dep = mod.dependents || {};
    var requiredBy = dep.required || [];
    var optionalBy = dep.optional || [];
    var loadAfterBy = dep.loadAfter || [];
    var loadBeforeBy = dep.loadBefore || [];

    var metaBits = [];
    if (mod.author) metaBits.push(esc(mod.author));
    if (mod.version) metaBits.push(esc(mod.version));
    if (mod.package && mod.package.kind) metaBits.push(esc(mod.package.kind) + " · " + fmtBytes(mod.package.sizeBytes));
    if (mod.sourceId) metaBits.push('<span style="font-family:var(--font-mono)">' + esc(mod.sourceId) + "</span>");

    var metaHtml = '<p class="detail-meta">' + metaBits.map(function (b) { return "<span>" + b + "</span>"; }).join("") + "</p>";

    // 内部名与显示名不同（实测 63/100 如此）：工坊里能搜到的只有内部名，提供复制
    var internalLine = "";
    if (mod.internalName && mod.internalName !== (mod.name || "")) {
      internalLine =
        '<p class="detail-en"><span>' + esc(mod.internalName) + "</span>" +
        '<button type="button" class="btn btn-quiet btn-sm" data-copy="' + esc(mod.internalName) + '">复制</button></p>';
    }

    // 依赖计数带。判据是「有没有内容」而不是「统计格是否为 0」：
    // 实测 StarCore 汉化依赖游戏本体 base、另有 28 个模组有已解析的顺序参照出边，
    // 按统计格判断会把这些唯一的依赖信息吞掉。
    var reqCount = (mod.requires || []).length;
    var loadAfterCount = (mod.loadAfter || []).length + (mod.loadBefore || []).length;
    var resolvedAfter = (mod.loadAfter || []).concat(mod.loadBefore || []).filter(function (r) {
      return r.status === "resolved";
    }).length;
    var missingRefs = (mod.loadAfter || []).concat(mod.loadBefore || []).filter(function (r) {
      return r.status === "not-present";
    }).length;

    var cells = [];
    if (reqCount) {
      cells.push('<div class="count-cell"><span class="count-num">' + fmtNum(reqCount) + "</span>" +
        '<span class="count-label">它依赖</span></div>');
    }
    if (requiredBy.length) {
      cells.push('<div class="count-cell"><span class="count-num">' + fmtNum(requiredBy.length) + "</span>" +
        '<span class="count-label">被必需</span></div>');
    }
    // 已解析与未找到分开显示，各自独立成格，不互相覆盖。
    // 措辞用「本机未找到」而不是「未安装」：扫描范围是本机目录，
    // 说「未安装」等于声称我们知道它存在于工坊且未被订阅，而这个数据我们没有
    // （workshop.ok 实测 100/100 为 false，Web API 不返回依赖字段）。
    if (resolvedAfter) {
      cells.push('<div class="count-cell"><span class="count-num">' + fmtNum(resolvedAfter) + "</span>" +
        '<span class="count-label">参照已找到</span></div>');
    }
    if (missingRefs) {
      cells.push('<div class="count-cell"><span class="count-num is-missing">' + fmtNum(missingRefs) + "</span>" +
        '<span class="count-label">参照本机未找到</span></div>');
    }
    if (optionalBy.length) {
      cells.push('<div class="count-cell"><span class="count-num">' + fmtNum(optionalBy.length) + "</span>" +
        '<span class="count-label">被可选</span></div>');
    }

    var countCells = cells.length
      ? '<div class="count-band">' + cells.join("") + "</div>"
      : '<p class="zero-line">本次扫描未发现与它相关的依赖声明。</p>';

    // 陷阱 3：字段空但正文提到依赖，必须提示
    var warn = "";
    if (
      !(mod.requires && mod.requires.length) &&
      !(mod.optional && mod.optional.length) &&
      mod.mentionsDepsInText
    ) {
      warn =
        '<p class="warn-note">该模组未声明机器可读依赖，但简介文字里提到了前置要求。安装前请看简介。</p>';
    }

    var html =
      '<div class="detail">' +
      // 返回入口：没有它，从订阅点进详情后就只能靠顶栏切，容易迷路。
      '<button type="button" class="detail-back" id="detail-back">← 返回订阅</button>' +
      '<div class="detail-head">' +
      titleBlock(mod) +
      internalLine +
      metaHtml +
      "</div>" +
      countCells +
      warn +
      // 简介先于关系：53% 的模组没有任何关系数据，若关系占首屏这些页面会是空的
      abstractSection(mod) +
      // 图先于清单：图给整体形状，清单给可核对的逐条证据。两者不重复替代。
      graphSection(mod) +
      // 「它依赖谁」
      relSection("必需依赖", mod.requires, {}) +
      // 措辞按官方语义写：includes 的真实含义是「这些若装了，必须排在我之前」，
      // 官方文档自己承认这个名字起得不好、易被读成「我包含它们」。
      // 所以标题不写「建议加载顺序」，写清方向，否则会被误读成「它需要这些」。
      relSection("有这些内容时，它排在它们之后", mod.loadAfter, {
        note: "来自 metadata includes。列出的内容没装也可以正常加载，只是缺了联动。",
      }) +
      relSection("有这些内容时，它排在它们之前", mod.loadBefore, {
        note: "来自 metadata sortBefore。同样不是硬要求。",
      }) +
      relSection("可选联动", mod.optional, {}) +
      // 「谁依赖它」
      relSection("被这些模组必需依赖", requiredBy, {}) +
      relSection("被这些模组列为顺序参照", loadAfterBy.concat(loadBeforeBy), {}) +
      relSection("被这些模组可选联动", optionalBy, {}) +
      "</div>";

    el.main.innerHTML = html;
    el.main.scrollTop = 0;
  }

  function renderAll() {
    renderList();
    renderSub();
    renderDetail();
  }

  // ---------------------------------------------------------------- 交互

  function setView(view) {
    state.view = view;
    document.documentElement.setAttribute("data-view", view);
    el.viewSub.classList.toggle("is-active", view === "subscribe");
    el.viewDetail.classList.toggle("is-active", view === "detail");
    el.viewSub.setAttribute("aria-selected", view === "subscribe");
    el.viewDetail.setAttribute("aria-selected", view === "detail");
    if (view === "subscribe") renderSub();
    else renderAll();
  }

  function selectMod(id) {
    state.selectedId = id;
    renderList();
    renderDetail();
    setView("detail");
    el.main.scrollTop = 0;
  }

  function requestTranslate() {
    var mod = state.byId[state.selectedId];
    if (!mod || !mod.descriptionClean) return;
    state.translating = true;
    renderDetail();

    var qs =
      "/api/translate?text=" + encodeURIComponent(mod.descriptionClean) + "&target=zh-CN";
    fetch(qs, { headers: { Accept: "application/json" } })
      .then(function (res) {
        return res.json();
      })
      .then(function (data) {
        if (data && data.text) {
          state.translated[mod.id] = data;
        } else {
          state.translated[mod.id] = {
            text: "",
            engine: "failed",
            note: "翻译服务暂时不可用，请稍后再试。",
          };
        }
      })
      .catch(function () {
        state.translated[mod.id] = {
          text: "",
          engine: "failed",
          note: "翻译服务暂时不可用，请稍后再试。",
        };
      })
      .then(function () {
        state.translating = false;
        renderDetail();
      });
  }

  function bind() {
    el.viewSub.addEventListener("click", function () {
      setView("subscribe");
    });
    el.viewDetail.addEventListener("click", function () {
      setView("detail");
    });

    el.subSearch.addEventListener("input", function () {
      state.subSearch = el.subSearch.value;
      renderSub();
    });

    // 窄屏标签下拉。change 不冒泡，不能挂在 click 委托上；
    // 绑在 subRoot 用捕获阶段收，这样下拉重绘后不需要重新绑定。
    el.subRoot.addEventListener(
      "change",
      function (e) {
        var sel = e.target;
        if (!sel || !sel.classList || !sel.classList.contains("sub-nav-select")) return;
        state.subGroup = sel.value;
        renderSub();
      },
      true
    );

    // 封面图加载失败的回退。挂在这里而不是 renderSub 里，有两个原因：
    //   1. renderSub 在搜索分支有一条提前 return（约 889 行），写在函数尾部
    //      会让搜索视图下的卡片拿不到回退；
    //   2. renderSub 每次重绘都调用，在函数体里写 addEventListener 会重复绑定。
    // error 事件不冒泡，所以必须用捕获阶段才收得到。
    // 空灰框读起来像「这张卡坏了」，而实际只是没取到图，回退成与无图模组同一句「无封面」。
    el.subRoot.addEventListener(
      "error",
      function (e) {
        var node = e.target;
        if (!node || node.tagName !== "IMG") return;
        var box = node.parentNode;
        if (!box || !box.classList || !box.classList.contains("sub-media")) return;
        box.innerHTML = '<span class="sub-media-none">无封面</span>';
      },
      true
    );

    // 订阅视图采用事件委托：分组、展开标签、展开整组、打开详情都在这里收。
    el.subRoot.addEventListener("click", function (e) {
      // 统计口径：默认收起，点开显示完整 5 句依据。
      // 首屏只留一行摘要，是为了把高度让给卡片；想看依据的人一点就有。
      if (e.target.closest("#sub-scope-more")) {
        state.scopeOpen = !state.scopeOpen;
        renderSub();
        return;
      }
      // 游戏维度在最前：它决定后面有哪些标签类目，所以点它必须先重置标签选择。
      // 不重置的后果：在 Starbound 选了「武器」，切到 Unturned 后 subGroup 仍是「武器」，
      // 而 Unturned 没有这个标签，渲染出来是空列表——用户会以为「Unturned 没有武器」。
      var gameItem = e.target.closest("[data-gm]");
      if (gameItem) {
        var gm = gameItem.getAttribute("data-gm");
        if (gm !== state.subGame) {
          state.subGame = gm;
          state.subGroup = "all";
          state.subOpen = {};
          state.subExpand = {};
          state.subTagsOpen = {};
        }
        renderSub();
        return;
      }

      var navItem = e.target.closest("[data-g]");
      if (navItem) {
        state.subGroup = navItem.getAttribute("data-g");
        renderSub();
        return;
      }

      // 窄屏下拉：change 不冒泡到 click 委托，所以单独在容器上收一次。
      // 用 closest 判 select，避免与上面的 [data-g] 分支混。
      if (e.target.closest(".sub-nav-select")) return;

      var toggle = e.target.closest("[data-toggle]");
      if (toggle) {
        var gk = toggle.getAttribute("data-toggle");
        var cur =
          state.subOpen[gk] !== undefined
            ? state.subOpen[gk]
            : (buildSubGroups().filter(function (g) {
                return g.key === gk;
              })[0] || { mods: [] }).mods.length >= 15;
        state.subOpen[gk] = !cur;
        renderSub();
        return;
      }

      var moreG = e.target.closest("[data-moreg]");
      if (moreG) {
        var gk2 = moreG.getAttribute("data-moreg");
        state.subExpand[gk2] = true;
        state.subOpen[gk2] = true;
        renderSub();
        return;
      }

      var moreT = e.target.closest("[data-moret]");
      if (moreT) {
        var mk = moreT.getAttribute("data-moret");
        state.subTagsOpen[mk] = !state.subTagsOpen[mk];
        renderSub();
        return;
      }

      var openBtn = e.target.closest("[data-open]");
      if (openBtn) {
        selectMod(openBtn.getAttribute("data-open"));
      }
    });

    el.list.addEventListener("click", function (e) {
      var row = e.target.closest(".mod-row");
      if (!row) return;
      selectMod(row.getAttribute("data-id"));
    });

    el.search.addEventListener("input", function () {
      state.search = el.search.value;
      renderList();
    });

    el.filters.addEventListener("click", function (e) {
      var btn = e.target.closest(".filter-btn");
      if (!btn) return;
      var all = el.filters.querySelectorAll(".filter-btn");
      Array.prototype.forEach.call(all, function (b) {
        b.classList.remove("is-active");
      });
      btn.classList.add("is-active");
      state.filter = btn.getAttribute("data-filter");
      renderList();
    });

    el.main.addEventListener("click", function (e) {
      var back = e.target.closest("#detail-back");
      if (back) {
        setView("subscribe");
        return;
      }
      var goto = e.target.closest("[data-goto]");
      if (goto) {
        selectMod(goto.getAttribute("data-goto"));
        return;
      }
      var act = e.target.closest("[data-abstract]");
      var more = e.target.closest("[data-more]");
      var copyEl = e.target.closest("[data-copy]");
      if (copyEl) {
        var text = copyEl.getAttribute("data-copy");
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () {
            copyEl.textContent = "已复制";
            setTimeout(function () {
              copyEl.textContent = "复制";
            }, 1500);
          });
        }
        return;
      }
      if (more) {
        var key = more.getAttribute("data-more");
        var restEl = document.getElementById("rel-rest-" + key);
        if (restEl) {
          var opened = restEl.classList.toggle("is-hidden") === false;
          more.textContent = opened ? "收起" : "展开其余";
          if (!opened) {
            var count = restEl.querySelectorAll(".rel-row").length;
            more.textContent = "展开其余 " + count + " 项";
          }
        }
        return;
      }
      if (!act) return;
      var kind = act.getAttribute("data-abstract");
      var mod = state.byId[state.selectedId];
      if (kind === "translate") {
        requestTranslate();
      } else if (kind === "expand") {
        var body = document.getElementById("abstract-body");
        if (body) {
          body.classList.toggle("is-open");
          act.textContent = body.classList.contains("is-open") ? "收起" : "展开全文";
        }
      } else if (kind === "origin" || kind === "trans") {
        var mod2 = state.byId[state.selectedId];
        if (!mod2) return;
        var t = state.translated[mod2.id];
        var bodyEl = document.getElementById("abstract-body");
        if (!bodyEl || !t || !t.text) return;
        bodyEl.textContent = kind === "trans" ? t.text : mod2.descriptionClean;
      }
    });

    el.themeToggle.addEventListener("click", function () {
      applyTheme(state.theme === "dark" ? "light" : "dark");
    });

    el.fsToggle.addEventListener("click", function () {
      cycleFontScale();
    });

    // 断点变化要重算「一行几张」，否则拉宽窗口后每组仍停在旧行数。
    var resizeTimer = null;
    var lastCols = subColumns();
    window.addEventListener("resize", function () {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () {
        var now = subColumns();
        if (now === lastCols) return;
        lastCols = now;
        if (state.view === "subscribe" && !state.subSearch.trim()) renderSub();
      }, 150);
    });

    el.rescan.addEventListener("click", function () {
      el.rescan.disabled = true;
      // 按住宽度：文字从「重新扫描」变成「扫描中 37/112」会变宽，
      // 不锁宽度就会把顶栏其他控件推一下（布局抖动）。
      // 用最宽的样本文案量一次真实宽度（4 位数够覆盖 5000 模组），
      // 量完立刻还原文案，中间不会有一帧被画出来。
      // 内联样式而不是改 styles.css：这是运行时的一次性布局锁定，
      // 不该写死进样式表，扫描结束就清掉。
      if (!el.rescan.style.minWidth) {
        var originalLabel = el.rescan.textContent;
        el.rescan.textContent = "扫描中 9999/9999";
        el.rescan.style.minWidth = Math.ceil(el.rescan.getBoundingClientRect().width) + "px";
        el.rescan.textContent = originalLabel;
      }
      el.rescan.textContent = "扫描中…";
      // 先清掉可能残留的旧定时器（连点两下不会叠出两个轮询）
      if (stopScanProgress) stopScanProgress();
      stopScanProgress = startScanProgressPolling(function (p) {
        // 只改按钮文字，不动整个页面：扫描期间界面必须保持可读，
        // 否则「重新扫描」等于把用户从正在看的详情里赶走。
        if (el.rescan.disabled) el.rescan.textContent = scanProgressLabel(p);
      });
      loadAtlas(true)
        .then(function () {
          renderAll();
        })
        .catch(function (err) {
          alert("重新扫描失败：" + err.message);
        })
        .then(function () {
          // 成功与失败都要停轮询，否则扫描结束后仍在每秒打两次接口。
          if (stopScanProgress) {
            stopScanProgress();
            stopScanProgress = null;
          }
          el.rescan.disabled = false;
          el.rescan.textContent = "重新扫描";
          el.rescan.style.minWidth = "";
        });
    });
  }

  // ---------------------------------------------------------------- 启动

  function init() {
    applyTheme(getTheme());
    applyFontScale(getFs());
    bind();
    loadAtlas(false)
      .then(function () {
        renderAll();
      })
      .catch(function (err) {
        el.main.innerHTML =
          '<div class="empty"><p class="empty-title">读取数据失败</p>' +
          '<p class="empty-hint">' + esc(err.message) + "</p>" +
          '<p class="empty-hint">请确认本地服务已启动：python3 server.py</p></div>';
      });
  }

  init();
})();
