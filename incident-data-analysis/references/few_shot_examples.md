# Few-shot示例

## 示例1：按类型统计事故数量
用户问题：最近30天各类型事故数量统计

SQL:
```sql
SELECT 
    event_type,
    CASE event_type
        WHEN 1 THEN '安全事故'
        WHEN 2 THEN '质量事故'
        WHEN 3 THEN '设备故障'
        WHEN 4 THEN '环境异常'
        WHEN 5 THEN '其他'
        ELSE '未知'
    END as type_name,
    COUNT(*) as count
FROM incident_events
WHERE event_time >= DATE_SUB(NOW(), INTERVAL 30 DAY)
GROUP BY event_type
ORDER BY count DESC
LIMIT 1000;
```

## 示例2：按严重程度统计趋势
用户问题：按严重程度统计最近3个月的事故趋势

SQL:
```sql
SELECT 
    DATE_FORMAT(event_time, '%Y-%m') as month,
    severity,
    CASE severity
        WHEN 1 THEN '轻微'
        WHEN 2 THEN '一般'
        WHEN 3 THEN '严重'
        WHEN 4 THEN '重大'
        WHEN 5 THEN '特大'
        ELSE '未知'
    END as severity_name,
    COUNT(*) as count
FROM incident_events
WHERE event_time >= DATE_SUB(NOW(), INTERVAL 3 MONTH)
GROUP BY DATE_FORMAT(event_time, '%Y-%m'), severity
ORDER BY month DESC, severity
LIMIT 1000;
```

## 示例3：部门统计
用户问题：各部门事故数量排名

SQL:
```sql
SELECT 
    department,
    COUNT(*) as incident_count,
    SUM(CASE WHEN severity >= 3 THEN 1 ELSE 0 END) as serious_count
FROM incident_events
WHERE event_time >= DATE_SUB(NOW(), INTERVAL 90 DAY)
GROUP BY department
ORDER BY incident_count DESC
LIMIT 1000;
```
