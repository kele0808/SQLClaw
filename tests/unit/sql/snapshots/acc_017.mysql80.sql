SELECT
  o.`department_key`,
  o.`department`,
  o.`work_order_count`,
  o.`avg_process_duration`
FROM (
  SELECT
    s.`department_key`,
    s.`department`,
    COALESCE(b1.`work_order_count`, 0) AS `work_order_count`,
    b2.`avg_process_duration` AS `avg_process_duration`
  FROM (
    SELECT
      `department_key`,
      `department`
    FROM (
      SELECT
        `t2`.`id` AS `department_key`,
        `t2`.`department_name` AS `department`,
        COUNT(DISTINCT `t0`.`id`) AS `work_order_count`
      FROM `t_work_order` AS t0
      LEFT JOIN `t_employee` AS `t1`
        ON `t0`.`handler_id` = `t1`.`id` AND `t1`.`is_deleted` = 0
      LEFT JOIN `t_department` AS `t2`
        ON `t1`.`department_id` = `t2`.`id` AND `t2`.`is_deleted` = 0
      WHERE
        `t0`.`is_deleted` = 0
        AND `t0`.`create_time` >= '2026-06-01 00:00:00'
        AND `t0`.`create_time` < '2026-07-01 00:00:00'
      GROUP BY
        `t2`.`id`,
        `t2`.`department_name`
    ) AS u0
    UNION
    SELECT
      `department_key`,
      `department`
    FROM (
      SELECT
        `t2`.`id` AS `department_key`,
        `t2`.`department_name` AS `department`,
        AVG(p0.v) AS `avg_process_duration`
      FROM `t_work_order` AS t0
      LEFT JOIN `t_employee` AS `t1`
        ON `t0`.`handler_id` = `t1`.`id` AND `t1`.`is_deleted` = 0
      LEFT JOIN `t_department` AS `t2`
        ON `t1`.`department_id` = `t2`.`id` AND `t2`.`is_deleted` = 0
      LEFT JOIN (
        SELECT
          `p`.`work_id` AS k0,
          SUM(`p`.`duration`) AS v
        FROM `t_work_process` AS p
        GROUP BY
          `p`.`work_id`
      ) AS p0
        ON p0.k0 = `t0`.`id`
      WHERE
        `t0`.`is_deleted` = 0
        AND `t0`.`create_time` >= '2026-06-01 00:00:00'
        AND `t0`.`create_time` < '2026-07-01 00:00:00'
      GROUP BY
        `t2`.`id`,
        `t2`.`department_name`
    ) AS u1
  ) AS s
  LEFT JOIN (
    SELECT
      `t2`.`id` AS `department_key`,
      `t2`.`department_name` AS `department`,
      COUNT(DISTINCT `t0`.`id`) AS `work_order_count`
    FROM `t_work_order` AS t0
    LEFT JOIN `t_employee` AS `t1`
      ON `t0`.`handler_id` = `t1`.`id` AND `t1`.`is_deleted` = 0
    LEFT JOIN `t_department` AS `t2`
      ON `t1`.`department_id` = `t2`.`id` AND `t2`.`is_deleted` = 0
    WHERE
      `t0`.`is_deleted` = 0
      AND `t0`.`create_time` >= '2026-06-01 00:00:00'
      AND `t0`.`create_time` < '2026-07-01 00:00:00'
    GROUP BY
      `t2`.`id`,
      `t2`.`department_name`
  ) AS b1
    ON s.`department_key` <=> b1.`department_key`
  LEFT JOIN (
    SELECT
      `t2`.`id` AS `department_key`,
      `t2`.`department_name` AS `department`,
      AVG(p0.v) AS `avg_process_duration`
    FROM `t_work_order` AS t0
    LEFT JOIN `t_employee` AS `t1`
      ON `t0`.`handler_id` = `t1`.`id` AND `t1`.`is_deleted` = 0
    LEFT JOIN `t_department` AS `t2`
      ON `t1`.`department_id` = `t2`.`id` AND `t2`.`is_deleted` = 0
    LEFT JOIN (
      SELECT
        `p`.`work_id` AS k0,
        SUM(`p`.`duration`) AS v
      FROM `t_work_process` AS p
      GROUP BY
        `p`.`work_id`
    ) AS p0
      ON p0.k0 = `t0`.`id`
    WHERE
      `t0`.`is_deleted` = 0
      AND `t0`.`create_time` >= '2026-06-01 00:00:00'
      AND `t0`.`create_time` < '2026-07-01 00:00:00'
    GROUP BY
      `t2`.`id`,
      `t2`.`department_name`
  ) AS b2
    ON s.`department_key` <=> b2.`department_key`
) AS o
ORDER BY
  o.`department_key` IS NULL,
  o.`department_key` ASC
LIMIT 100
