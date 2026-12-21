SELECT
  o.`industry_key`,
  o.`industry`,
  o.`work_order_count`
FROM (
  SELECT
    k.*
  FROM (
    SELECT
      r.*,
      1 + (
        SELECT
          COUNT(*)
        FROM (
          SELECT
            n.*
          FROM (
            SELECT
              b1.`industry_key`,
              b1.`industry`,
              b1.`work_order_count` AS `work_order_count`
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
            ) AS b1
          ) AS n
          WHERE
            NOT n.`work_order_count` IS NULL
        ) AS rr
        WHERE
          (
            (
              (
                rr.`work_order_count` > r.`work_order_count`
                OR (
                  NOT rr.`work_order_count` IS NULL AND r.`work_order_count` IS NULL
                )
              )
            )
          )
      ) AS `_t2s_rank`
    FROM (
      SELECT
        n.*
      FROM (
        SELECT
          b1.`industry_key`,
          b1.`industry`,
          b1.`work_order_count` AS `work_order_count`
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
        ) AS b1
      ) AS n
      WHERE
        NOT n.`work_order_count` IS NULL
    ) AS r
  ) AS k
  WHERE
    k.`_t2s_rank` <= 1
) AS o
ORDER BY
  o.`industry_key` IS NULL,
  o.`industry_key` ASC
LIMIT 100
