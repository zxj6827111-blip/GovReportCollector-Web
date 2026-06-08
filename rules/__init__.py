"""
规则模块
"""
from .loader import (
    RuleLoader,
    RegionRule,
    get_rule_loader,
    get_region_by_url,
    get_region_name_by_url
)

__all__ = [
    "RuleLoader",
    "RegionRule", 
    "get_rule_loader",
    "get_region_by_url",
    "get_region_name_by_url"
]
