-- OFA schema v3 —— 积分包明细（复刻 wb-switch 账号卡的「全部积分包」）。
--
-- 只存白名单字段的 JSON 数组：[{remaining,capacity,expireAt,label,status}]；
-- `used` / `expiringSoon` / `expired` 是展示派生值，读取时按当前时刻计算，
-- 不落库（否则一个包到期后仍会显示「未过期」直到下次刷新）。
--
-- 旧列（credits_remaining / credits_capacity / credits_soonest_expire_at）保持不变，
-- 老客户端不受影响。

ALTER TABLE accounts ADD COLUMN credits_packages_json TEXT;
