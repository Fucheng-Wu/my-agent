#!/usr/bin/env python3
"""
事故事件数据分析总结器
整合SQL查询和指标计算，输出用户友好的分析报告
"""

import json
import os
from typing import Dict, Any
from anthropic import Anthropic
from anthropic.types import TextBlock
from dotenv import load_dotenv

from .nl2sql_enhanced import IncidentNL2SQL
from .metrics_calculator_enhanced import IncidentMetricsCalculator

load_dotenv()


class IncidentAnalyzer:
    def __init__(self):
        base_url = os.getenv("ANTHROPIC_BASE_URL")
        api_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")

        if base_url:
            self.client = Anthropic(base_url=base_url, api_key=api_key)
        else:
            self.client = Anthropic(api_key=api_key)

        self.model = os.getenv("MODEL_ID", "claude-sonnet-4-6")
        self.nl2sql = IncidentNL2SQL()
        self.metrics_calc = IncidentMetricsCalculator()

    def analyze(self, user_question: str) -> Dict[str, Any]:
        print(f"[1/3] 正在生成SQL并查询数据...")
        sql_result = self.nl2sql.execute(user_question)

        if not sql_result["success"]:
            return {
                "error": sql_result["error"],
                "sql": sql_result["sql"],
                "report": f"查询失败：{sql_result['error']}",
            }

        print(f"[2/3] 正在计算统计指标...")
        metrics_result = self.metrics_calc.calculate(
            sql_result["sql"], user_question=user_question
        )

        print(f"[3/3] 正在生成分析报告...")
        report = self._generate_report(user_question, sql_result, metrics_result)

        return {
            "user_question": user_question,
            "sql": sql_result["sql"],
            "raw_data": sql_result["data"],
            "metrics": metrics_result["metrics"],
            "metrics_definition": metrics_result.get("metrics_definition", []),
            "calculation_code": metrics_result.get("code", ""),
            "report": report,
        }

    def _generate_report(
        self, user_question: str, sql_result: Dict, metrics_result: Dict
    ) -> str:
        data_summary = {
            "row_count": sql_result["row_count"],
            "sql": sql_result["sql"],
            "data_preview": sql_result["data"][:5] if sql_result["data"] else [],
        }

        metrics_summary = {
            "metrics": metrics_result.get("metrics", []),
            "summary": metrics_result.get("summary", ""),
        }

        system_prompt = """你是一个专业的动力电池工厂事故事件数据分析专家。
请基于SQL查询结果和统计指标，生成一份专业、清晰、可操作的分析报告。

输出格式要求：
## 查询摘要
[简要说明查询范围、数据量、时间跨度]

## 核心指标
| 指标名称 | 数值 | 单位 | 说明 |
|---------|------|------|------|
| XXX | YYY | 次 | ... |

## 数据分析
[详细分析，按类型、时间、部门等维度分析]

## 关键发现
- **[发现1标题]**: [详细说明和数据支撑]
- **[发现2标题]**: [详细说明和数据支撑]

## 行动建议
1. [具体可执行的建议]
2. [具体可执行的建议]

注意事项：
1. 数据不足时使用谨慎措辞（如"趋势显示"、"可能"）
2. 重点数据使用加粗突出
3. 结论必须有数据支撑
4. 建议要具体可落地
"""

        user_prompt = f"""用户问题：{user_question}

SQL查询摘要：
{json.dumps(data_summary, ensure_ascii=False, indent=2, default=str)}

统计指标结果：
{json.dumps(metrics_summary, ensure_ascii=False, indent=2, default=str)}

请生成分析报告。"""

        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}],
            )

            report = ""
            for content in response.content:
                if isinstance(content, TextBlock):
                    report = content.text.strip()
                    break

            return report
        except Exception as e:
            return f"生成报告失败: {e}"

    def close(self):
        if self.nl2sql:
            self.nl2sql.close()
        if self.metrics_calc:
            self.metrics_calc.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
