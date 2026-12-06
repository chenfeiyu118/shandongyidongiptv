#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
山东移动单播源地址同步脚本

作用：只更新播放地址（url / catchup-source / resolution），
绝不新增、绝不删减、绝不重排频道；分组、台标、频道名一律保持原样。

数据来源：只用「山东移动」源（sggc 的 SDM 系列：通用版 + 临沂版）。
sggc 仓库里 SDU=联通、SDT=电信，与本脚本无关，不会被引用。
地址层面还有硬校验：只接受 chinamobile.com 移动 IPTV 地址段，其它运营商地址直接丢弃。

用法：
    python update_iptv.py            # 更新并写入 SDYD.m3u
    python update_iptv.py --check    # 只报告，不写文件
"""

import argparse
import re
import sys
import urllib.request

# 要维护的文件（相对于仓库根目录）
TARGET = "SDYD.m3u"

# 上游源，按优先级排序；前一个取不到就用下一个
# 注意：全部为「山东移动」源，禁止加入联通(SDU)/电信(SDT)源
SOURCES = [
    "https://raw.githubusercontent.com/sggc/SDU-IPTV-PRO/main/SDM-Unicast.m3u",
    "https://raw.githubusercontent.com/sggc/SDU-IPTV-PRO/main/SDM-Unicast/SDM-Unicast-Linyi.m3u",
]

# 地址段过滤：只接受这些前缀的地址，避免被别的运营商源污染
URL_PREFIX_ALLOW = ("http://ucdn.sd.chinamobile.com:8089/", "http://ucdn-zte.sd.chinamobile.com:8089/")

TIMEOUT = 20


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8-sig", errors="ignore")


def parse_m3u(text):
    """解析成 [{meta, name, url}]"""
    items, meta = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            meta = line
        elif line and not line.startswith("#") and meta:
            items.append({"meta": meta, "name": attr(meta, "tvg-name") or meta.rsplit(",", 1)[-1], "url": line})
            meta = None
    return items


def attr(meta, key):
    m = re.search(r'%s="([^"]*)"' % re.escape(key), meta)
    return m.group(1) if m else None


def norm(name):
    """频道名归一化：CCTV-1 综合 / CCTV1 / CCTV1高清 都归到 CCTV1"""
    n = name.strip()
    m = re.match(r"(?i)cctv[- ]?(\d+\+?)\s*(.*)", n)
    if m:
        return "CCTV" + m.group(1).replace(" ", "")
    n = re.sub(r"[- ]?(超高清|高清|HD|4K)$", "", n, flags=re.I)
    return n.replace(" ", "").replace("-", "")


def rewrite_meta(meta, new_url, src_meta=None):
    """保留原 meta 的风格，只换地址相关字段"""
    out = meta
    # 换 catchup-source（用新地址拼同样的模板）
    if "catchup-source=" in out:
        out = re.sub(r'catchup-source="[^"]*"',
                     'catchup-source="%s?startTime=${(b)10}&endTime=${(e)10}"' % new_url, out)
    # 分辨率跟着上游更新（仅当上游给了值）
    if src_meta:
        res = attr(src_meta, "resolution")
        if res:
            if "resolution=" in out:
                out = re.sub(r'resolution="[^"]*"', 'resolution="%s"' % res, out)
            else:
                out = out.replace('group-title=', 'resolution="%s" group-title=' % res, 1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只报告不写文件")
    args = ap.parse_args()

    target_text = fetch_file_or_local(TARGET)
    if not target_text:
        sys.exit("找不到 %s" % TARGET)
    mine = parse_m3u(target_text)

    upstream, used_source = [], None
    for s in SOURCES:
        try:
            upstream = parse_m3u(fetch(s))
            used_source = s
            if len(upstream) > 50:
                break
        except Exception as e:
            print("  源不可用：%s (%s)" % (s, e))
    if not upstream:
        sys.exit("所有上游源都取不到，本次不更新")

    index = {}
    for it in upstream:
        if not it["url"].startswith(URL_PREFIX_ALLOW):
            continue
        index.setdefault(norm(it["name"]), []).append(it)

    replaced, kept, missing = [], [], []
    lines = target_text.splitlines()
    # 按 url 定位到原文件中的那一行，逐行替换
    new_lines = []
    url_map = {}
    for it in mine:
        # 备用频道分组里的条目是手工维护的备份线路，一律不动
        if attr(it["meta"], "group-title") == "备用频道" or it["name"].endswith(("备", "备用A", "备用B")):
            kept.append(it["name"])
            continue
        cands = index.get(norm(it["name"]), [])
        if not cands:
            missing.append(it["name"])
            continue
        if any(c["url"] == it["url"] for c in cands):
            kept.append(it["name"])
            continue
        # 优先挑名字完全一致的，其次才是归一化后同名的
        same = [c for c in cands if c["name"].strip() == it["name"].strip()]
        best = (same or cands)[0]
        url_map[it["url"]] = (best["url"], it, best)

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXTINF") and i + 1 < len(lines):
            u = lines[i + 1].strip()
            if u in url_map:
                new_url, old_it, src = url_map[u]
                new_lines.append(rewrite_meta(line, new_url, src["meta"]))
                new_lines.append(new_url)
                replaced.append(new_url)
                i += 2
                continue
        new_lines.append(line)
        i += 1

    # 硬校验：频道条数和地址行数必须与原文件一致，防止误增误删
    old_ext = sum(1 for l in lines if l.startswith("#EXTINF"))
    new_ext = sum(1 for l in new_lines if l.startswith("#EXTINF"))
    if old_ext != new_ext:
        sys.exit("频道数发生变化（%d → %d），为保护你的名单，本次拒绝写入" % (old_ext, new_ext))

    out = "\n".join(new_lines) + "\n"
    out = out.replace("\n", "\r\n") if "\r\n" in target_text else out

    print("上游：%s（%d 条）" % (used_source, len(upstream)))
    print("频道 %d 个（未新增、未删除）：地址未变 %d，已换新地址 %d，上游查不到 %d"
          % (len(mine), len(kept), len(replaced), len(missing)))
    if replaced:
        print("\n已更新的频道：")
        for n in replaced[:40]:
            print("  ·", n)
    if missing:
        print("\n上游没有、保持原样的频道（可能是本地特色台或上游已下架）：")
        for n in missing:
            print("  ·", n)

    if not replaced:
        print("\n地址全部有效，无需改动，跳过写入")
        return

    if not args.check:
        with open(TARGET, "w", encoding="utf-8", newline="") as f:
            f.write(out)
        print("\n已写入 %s" % TARGET)
    else:
        print("\n--check 模式，未写入文件")


def fetch_file_or_local(path):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None


if __name__ == "__main__":
    main()
