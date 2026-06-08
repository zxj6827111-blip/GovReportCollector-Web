# Site Profiles (Annual Report)

This tool supports fixed collection profiles to avoid rule conflicts across cities.
Select the profile from the "采集类型" dropdown and click "保存设置".

Profiles
1) AUTO
   - Default behavior.
   - Ignores annual-report menu links that point back to the current page.
   - Tries section-based extraction first, then falls back to keyword scanning.

2) 南京 (Nanjing)
   - Keeps annual-report menu links (does not ignore self-links).
   - Suitable for pages where the menu navigation is the primary entry.

3) 淮安 (Huai'an)
   - Skips section-based extraction (goes straight to keyword scanning).
   - Suitable for button-grid/portal-style pages without clear section titles.

4) 宿迁 (Suqian)
   - Ignores annual-report menu links that point back to the current page.
   - Uses section titles such as "县区" / "政府部门" when present.

Notes
- The selected profile only affects how entry links are collected.
- The report parsing, pagination, and year filtering remain the same across profiles.
- If a site changes structure, adjust or add a profile instead of changing core logic.
