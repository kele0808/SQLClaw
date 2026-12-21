SELECT
  o.`industry_key`,
  o.`industry`,
  o.`created_completed_work_order_count`,
  o.`work_order_count`,
  o.`work_order_completion_rate`
FROM (
  SELECT
    r.*,
    r.`created_completed_work_order_count` / NULLIF(r.`work_order_count`, 0) AS `work_order_completion_rate`
  FROM (
    SELECT
      b1.`industry_key`,
      b1.`industry`,
      b1.`created_completed_work_order_count` AS `created_completed_work_order_count`,
      b1.`work_order_count` AS `work_order_count`
    FROM (
      SELECT
        `t1`.`id` AS `industry_key`,
        `t1`.`industry_name` AS `industry`,
        COUNT(DISTINCT CASE WHEN `t0`.`status` = 3 THEN `t0`.`id` END) AS `created_completed_work_order_count`,
        COUNT(DISTINCT `t0`.`id`) AS `work_order_count`
      FROM `t_work_order` AS t0
      LEFT JOIN `t_industry` AS `t1`
        ON `t0`.`industry_id` = `t1`.`id`
      WHERE
        `t0`.`is_deleted` = 0
        AND `t0`.`create_time` >= '2026-06-01 00:00:00'
        AND `t0`.`create_time` < '2026-07-01 00:00:00'
      GROUP BY
        `t1`.`id`,
        `t1`.`industry_name`
    ) AS b1
  ) AS r
) AS o
ORDER BY
  o.`industry_key` IS NULL,
  o.`industry_key` ASC
LIMIT 100
