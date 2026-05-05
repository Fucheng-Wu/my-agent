#!/usr/bin/env python3
"""
事故事件数据指标计算器
增强版：自动分析指标、安全执行、支持复杂统计
"""

import json
import os
import re
import subprocess
import tempfile
from typing import List, Dict, Any
from pathlib import Path

import pymysql
from dotenv import load_dotenv
from anthropic import Anthropic
from anthropic.types import TextBlock

load_dotenv()


class IncidentMetricsCalculator:
    def __init__(self, db_config: dict = None):
        self.db_config = db_config or {
            "host": os.getenv("DB_HOST", "localhost"),
            "port": int(os.getenv("DB_PORT", "3306")),
            "user": os.getenv("DB_USER", "root"),
            "password": os.getenv("DB_PASSWORD", ""),
            "database": os.getenv("DB_NAME", ""),
        }

        base_url = os.getenv("ANTHROPIC_BASE_URL")
        api_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")

        if base_url:
            self.client = Anthropic(base_url=base_url, api_key=api_key)
        else:
            self.client = Anthropic(api_key=api_key)

        self.model = os.getenv("MODEL_ID", "claude-sonnet-4-6")
        self.conn = None
        self._connect_db()

    def _connect_db(self):
        try:
            self.conn = pymysql.connect(
                host=self.db_config["host"],
                port=self.db_config["port"],
                user=self.db_config["user"],
                password=self.db_config["password"],
                database=self.db_config["database"]
                if self.db_config["database"]
                else None,
                charset="utf8mb4",
                cursorclass=pymysql.cursors.DictCursor,
            )
        except pymysql.Error as e:
            raise ConnectionError(f"数据库连接失败: {e}")

    def execute_sql(self, sql: str) -> List[Dict]:
        try:
            with self.conn.cursor() as cursor:
                cursor.execute(sql)
                return cursor.fetchall()
        except pymysql.Error as e:
            raise RuntimeError(f"SQL执行失败: {e}")

    def analyze_required_metrics(
        self, user_question: str, data_sample: List[Dict]
    ) -> List[Dict]:
        """
        根据用户问题和数据样本自动分析需要计算的指标
        """
        data_json = json.dumps(
            data_sample[:3], ensure_ascii=False, indent=2, default=str
        )

        system_prompt = """你是一个专业的动力电池工厂事故事件数据分析师。
根据用户问题和数据样本，分析需要计算哪些统计指标。

请输出JSON格式，包含以下字段：
- name: 指标名称（中文）
- field: 对应数据字段名
- method: 计算方法（count, sum, mean, max, min, percentile, ratio, trend等）
- description: 指标说明
- unit: 单位

示例：
[
    {"name": "事故总数", "field": "id", "method": "count", "description": "统计期间发生的事故总数量", "unit": "起"},
    {"name": "平均严重度", "field": "severity", "method": "mean", "description": "事故严重程度平均值", "unit": "级"}
]

只输出JSON数组，不要任何解释。"""

        user_prompt = f"""用户问题：{user_question}

数据样本（前3行）：
{data_json}

请分析需要计算哪些统计指标？只输出JSON数组。"""

        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=1024,
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}],
            )

            metrics_text = ""
            for content in response.content:
                if isinstance(content, TextBlock):
                    metrics_text = content.text.strip()
                    break

            metrics_text = re.sub(r"^```json\s*", "", metrics_text)
            metrics_text = re.sub(r"^```\s*", "", metrics_text)
            metrics_text = re.sub(r"\s*```$", "", metrics_text)

            return json.loads(metrics_text)
        except Exception as e:
            return [
                {
                    "name": "数据条数",
                    "field": "id",
                    "method": "count",
                    "description": "数据总条数",
                    "unit": "条",
                }
            ]

    def _generate_calculation_code(
        self, metrics: List[Dict], data_sample: List[Dict]
    ) -> str:
        metrics_json = json.dumps(metrics, ensure_ascii=False, indent=2)
        data_json = json.dumps(
            data_sample[:5], ensure_ascii=False, indent=2, default=str
        )

        system_prompt = """你是一个专业的Python数据分析师。
请根据给定的统计指标定义和数据样本，编写Python代码计算这些指标。

要求：
1. 只使用Python标准库（json, statistics, collections, datetime）
2. 代码必须是一个完整的函数，名为 `calculate_metrics`
3. 函数接收 `data` 参数（数据列表），返回指标结果字典
4. 包含适当的错误处理（除零错误、空数据等）
5. 只输出代码，不要任何解释
6. 处理日期字段的排序和比较
7. 对于百分比指标，保留2位小数
8. 分母为0时返回None并记录说明

输出格式：
```python
import json
import statistics
from collections import defaultdict
from datetime import datetime

def calculate_metrics(data):
    if not data:
        return {"metrics": [], "data": [], "summary": "无数据"}
    
    result = {
        "metrics": [],
        "data": data,
        "summary": ""
    }
    
    # 计算逻辑...
    
    return result
```"""

        user_prompt = f"""请编写计算代码：

统计指标定义：
{metrics_json}

数据样本（前5行）：
{data_json}

请编写calculate_metrics函数。"""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=4096,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )

        code = ""
        for content in response.content:
            if isinstance(content, TextBlock):
                code = content.text.strip()
                break

        code = re.sub(r"^```python\s*", "", code)
        code = re.sub(r"^```\s*", "", code)
        code = re.sub(r"\s*```$", "", code)

        return code

    def _execute_code(self, code: str, data: List[Dict]) -> Dict:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".py", delete=False, encoding="utf-8"
        ) as f:
            f.write(code)
            f.write("\n\n# Execute\n")
            f.write("import json\n")
            f.write(f"data = {json.dumps(data, ensure_ascii=False, default=str)}\n")
            f.write("result = calculate_metrics(data)\n")
            f.write("print(json.dumps(result, ensure_ascii=False, default=str))\n")
            temp_path = f.name

        try:
            result = subprocess.run(
                ["python", temp_path],
                capture_output=True,
                text=True,
                timeout=30,
                encoding="utf-8",
            )

            if result.returncode != 0:
                raise RuntimeError(f"代码执行失败: {result.stderr}")

            output = result.stdout.strip()
            return json.loads(output)
        finally:
            os.unlink(temp_path)

    def calculate(
        self, sql: str, user_question: str = None, metrics: List[Dict] = None
    ) -> Dict:
        data = self.execute_sql(sql)

        if not data:
            return {"metrics": [], "data": [], "sql": sql, "error": "SQL查询无数据返回"}

        if metrics is None and user_question:
            metrics = self.analyze_required_metrics(user_question, data)

        code = self._generate_calculation_code(metrics, data)
        result = self._execute_code(code, data)

        return {
            "metrics": result.get("metrics", []),
            "data": result.get("data", data),
            "sql": sql,
            "code": code,
            "summary": result.get("summary", ""),
            "metrics_definition": metrics,
        }

    def close(self):
        if self.conn:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
