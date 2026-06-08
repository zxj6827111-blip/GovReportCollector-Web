"""
规则加载器模块
用于从 JSON 文件动态加载区县规则配置
"""
import os
import json
import sys
from typing import Dict, List, Optional

class RegionRule:
    """区县规则类"""
    def __init__(self, data: dict, file_path: str = ""):
        self.name = data.get("name", "未知区县")
        self.province = data.get("province", "")  # 省份
        self.city = data.get("city", "")  # 城市
        self.domain = data.get("domain", "")
        self.domain_match = data.get("domain_match", "endswith")  # endswith 或 contains
        self.entry_url = data.get("entry_url", "")
        self.page_type = data.get("page_type", "navigation_index")  # navigation_index 或 direct_list
        self.profile = data.get("profile", "自动")
        self.is_subsite = data.get("is_subsite", False)
        
        # 分页设置
        pagination = data.get("pagination", {})
        self.pagination_type = pagination.get("type", "standard")
        self.max_pages = pagination.get("max_pages", 50)
        self.pagination_offset = pagination.get("offset", 1)
        
        # 功能特性
        features = data.get("features", {})
        self.stop_after_found = features.get("stop_after_found", False)
        self.allow_category = features.get("allow_category", True)
        self.features = features
        
        # 来源文件
        self.source_file = file_path
    
    def match_domain(self, netloc: str) -> bool:
        """检查域名是否匹配此规则"""
        netloc_lower = netloc.lower()
        if self.domain_match == "contains":
            return self.domain.lower() in netloc_lower
        else:  # endswith
            return netloc_lower.endswith(self.domain.lower())
    
    def __repr__(self):
        return f"RegionRule({self.name}, {self.domain})"


class RuleLoader:
    """规则加载器"""
    
    def __init__(self, rules_dir: str = None):
        if rules_dir is None:
            possible_paths = []
            
            # 1. 如果是 PyInstaller 打包环境
            if hasattr(sys, '_MEIPASS'):
                # 内部打包路径
                possible_paths.append(os.path.join(sys._MEIPASS, "rules"))
            
            # 2. EXE 同级目录 (适用于 --onedir 模式下外部放置 rules)
            if hasattr(sys, 'executable'):
                exe_dir = os.path.dirname(sys.executable)
                possible_paths.append(os.path.join(exe_dir, "rules"))
                # 考虑到 PyInstaller 6.x 可能把数据放在 _internal
                possible_paths.append(os.path.join(exe_dir, "_internal", "rules"))
            
            # 3. 开发环境路径 (相对于 loader.py)
            try:
                dev_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "rules")
                possible_paths.append(dev_path)
            except Exception:
                pass
                
            # 遍历寻找第一个存在的目录
            rules_dir = None
            for p in possible_paths:
                if p and os.path.exists(p) and os.path.isdir(p):
                    rules_dir = p
                    break
            
            # 如果都没找到，默认使用第一个可能的路径（虽然不存在）
            if not rules_dir:
                rules_dir = possible_paths[0] if possible_paths else "rules"
        
        self.rules_dir = rules_dir
        # 记录一下最终选定的路径以便调试（可选）
        # print(f"DEBUG: Selected rules_dir: {self.rules_dir}")
        
        self.rules: List[RegionRule] = []
        self._load_all_rules()
    
    def _load_all_rules(self):
        """加载所有规则文件"""
        self.rules = []
        if not os.path.exists(self.rules_dir):
            return
        
        # 遍历所有城市目录
        for city_name in os.listdir(self.rules_dir):
            city_path = os.path.join(self.rules_dir, city_name)
            if not os.path.isdir(city_path):
                continue
            
            # 遍历该城市下的所有 JSON 文件
            for filename in os.listdir(city_path):
                if not filename.endswith(".json"):
                    continue
                file_path = os.path.join(city_path, filename)
                try:
                    with open(file_path, "r", encoding="utf-8-sig") as f:
                        data = json.load(f)
                    rule = RegionRule(data, file_path)
                    self.rules.append(rule)
                except Exception as e:
                    print(f"[WARN] 加载规则文件失败 {file_path}: {e}")
    
    def reload(self):
        """重新加载所有规则"""
        self._load_all_rules()
    
    def get_rule_by_domain(self, netloc: str) -> Optional[RegionRule]:
        """根据域名查找匹配的规则"""
        netloc_lower = netloc.lower()
        
        # 优先匹配 contains 类型（更精确的子域名匹配）
        for rule in self.rules:
            if rule.domain_match == "contains" and rule.match_domain(netloc_lower):
                return rule
        
        # 再匹配 endswith 类型
        for rule in self.rules:
            if rule.domain_match == "endswith" and rule.match_domain(netloc_lower):
                return rule
        
        return None

    def get_rule_by_url(self, url: str) -> Optional[RegionRule]:
        """根据 URL 获取匹配的规则，优先 entry_url 路径"""
        try:
            from urllib.parse import urlsplit
            parts = urlsplit(url)
        except Exception:
            return None
        netloc_lower = (parts.netloc or "").lower()
        if not netloc_lower:
            return None
        candidates = [rule for rule in self.rules if rule.match_domain(netloc_lower)]
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        path_lower = (parts.path or "/").lower()
        best_rule = None
        best_len = -1
        for rule in candidates:
            entry_url = rule.entry_url or ""
            if not entry_url:
                continue
            try:
                entry_parts = urlsplit(entry_url)
            except Exception:
                continue
            entry_path = (entry_parts.path or "/").lower()
            if not entry_path:
                continue
            entry_dir = entry_path
            if not entry_dir.endswith("/"):
                if "/" in entry_dir:
                    entry_dir = entry_dir.rsplit("/", 1)[0] + "/"
                else:
                    entry_dir = "/"
            if entry_dir == "/":
                continue
            if path_lower.startswith(entry_dir):
                if len(entry_dir) > best_len:
                    best_len = len(entry_dir)
                    best_rule = rule

        return best_rule
    
    def get_rule_by_name(self, name: str) -> Optional[RegionRule]:
        """根据名称查找规则"""
        for rule in self.rules:
            if rule.name == name:
                return rule
        return None
    
    def get_all_region_names(self) -> List[str]:
        """获取所有区县名称列表"""
        return [rule.name for rule in self.rules]
    
    def get_regions_by_profile(self, profile: str) -> List[RegionRule]:
        """按采集类型获取区县列表"""
        return [rule for rule in self.rules if rule.profile == profile]
    
    def get_subsite_domains(self) -> List[str]:
        """获取所有子站点域名（用于翻页判断）"""
        return [rule.domain for rule in self.rules if rule.is_subsite]
    
    def get_region_hierarchy(self) -> Dict[str, Dict[str, List[str]]]:
        """
        获取地区层级结构，用于UI地区联动选择器
        返回格式: {省份: {城市: [区县名列表]}}
        """
        hierarchy: Dict[str, Dict[str, List[str]]] = {}
        
        for rule in self.rules:
            province = rule.province or "未分类"
            city = rule.city or "未分类"
            name = rule.name
            
            if province not in hierarchy:
                hierarchy[province] = {}
            if city not in hierarchy[province]:
                hierarchy[province][city] = []
            if name not in hierarchy[province][city]:
                hierarchy[province][city].append(name)
        
        # 对每个城市的区县列表排序
        for province in hierarchy:
            for city in hierarchy[province]:
                hierarchy[province][city].sort()
        
        return hierarchy
    
    def get_rule_by_city_and_name(self, city: str, name: str) -> Optional['RegionRule']:
        """根据城市和区县名查找规则"""
        for rule in self.rules:
            if rule.city == city and rule.name == name:
                return rule
        return None


# 全局规则加载器实例
_rule_loader: Optional[RuleLoader] = None

def get_rule_loader() -> RuleLoader:
    """获取全局规则加载器实例"""
    global _rule_loader
    if _rule_loader is None:
        _rule_loader = RuleLoader()
    return _rule_loader

def get_region_by_url(url: str) -> Optional[RegionRule]:
    """根据 URL 获取区县规则"""
    return get_rule_loader().get_rule_by_url(url)

def get_region_name_by_url(url: str) -> Optional[str]:
    """根据 URL 获取区县名称"""
    rule = get_region_by_url(url)
    return rule.name if rule else None
