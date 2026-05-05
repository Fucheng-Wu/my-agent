# 业务规则映射

## 事故类型定义
- event_type = 1: 安全事故
- event_type = 2: 质量事故
- event_type = 3: 设备故障
- event_type = 4: 环境异常
- event_type = 5: 其他

## 严重程度定义
- severity = 1: 轻微（记录教育）
- severity = 2: 一般（通报批评）
- severity = 3: 严重（经济处罚）
- severity = 4: 重大（停产整改）
- severity = 5: 特大（上报监管）

## 处理状态定义
- status = 0: 待处理
- status = 1: 处理中
- status = 2: 已完成
- status = 3: 已关闭

## 责任部门映射
- dept_code 开头为 'PD': 生产部
- dept_code 开头为 'QD': 质量部
- dept_code 开头为 'ED': 工程部
- dept_code 开头为 'SD': 安全部
- dept_code 开头为 'TD': 技术部
