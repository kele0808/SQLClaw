SELECT
  o.`industry_key`,
  o.`industry`,
  o.`work_order_count`,
  o.`work_order_count__mom`
FROM (
  SELECT
    s.`industry_key`,
    s.`industry`,
    COALESCE(b1.`work_order_count`, 0) AS `work_order_count`,
    COALESCE(b2.`work_order_count__mom`, 0) AS `work_order_count__mom`
  FROM (
    SELECT
      `industry_key`,
      `industry`
    FROM (
      SELECT
        `t1`.`id` AS `industry_key`,
        `t1`.`industry_name` AS `industry`,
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
    ) AS u0
    UNION
    SELECT
      `industry_key`,
      `industry`
    FROM (
      SELECT
        `t1`.`id` AS `industry_key`,
        `t1`.`industry_name` AS `industry`,
        COUNT(DISTINCT `t0`.`id`) AS `work_order_count__mom`
      FROM `t_work_order` AS t0
      LEFT JOIN `t_industry` AS `t1`
        ON `t0`.`industry_id` = `t1`.`id`
      WHERE
        `t0`.`is_deleted` = 0
        AND `t0`.`create_time` >= '2026-05-01 00:00:00'
        AND `t0`.`create_time` < '2026-06-01 00:00:00'
      GROUP BY
        `t1`.`id`,
        `t1`.`industry_name`
    ) AS u1
  ) AS s
  LEFT JOIN (
    SELECT
      `t1`.`id` AS `industry_key`,
      `t1`.`industry_name` AS `industry`,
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
    ON s.`industry_key` <=> b1.`industry_key` AND s.`industry` <=> b1.`industry`
  LEFT JOIN (
    SELECT
      `t1`.`id` AS `industry_key`,
      `t1`.`industry_name` AS `industry`,
      COUNT(DISTINCT `t0`.`id`) AS `work_order_count__mom`
    FROM `t_work_order` AS t0
    LEFT JOIN `t_industry` AS `t1`
      ON `t0`.`industry_id` = `t1`.`id`
    WHERE
      `t0`.`is_deleted` = 0
      AND `t0`.`create_time` >= '2026-05-01 00:00:00'
      AND `t0`.`create_time` < '2026-06-01 00:00:00'
    GROUP BY
      `t1`.`id`,
      `t1`.`industry_name`
  ) AS b2
    ON s.`industry_key` <=> b2.`industry_key` AND s.`industry` <=> b2.`industry`
) AS o
ORDER BY
  o.`industry_key` IS NULL,
  o.`industry_key` ASC
LIMIT 100
