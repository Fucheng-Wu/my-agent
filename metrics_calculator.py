#!/usr/bin/env python3
"""
metrics_calculator.py - 统计指标计算器

功能：
- 接收SQL语句和统计指标定义
- 执行SQL获取数据
- 生成Python代码计算指标
- 输出结构化JSON/表格

输出格式：
{
    "metrics": [
        {
            "name": "指标名称",
            "value": 数值,
            "unit": "单位",
            "description": "描述"
        }
    ],
    "data": [...],
    "sql": "执行的SQL"
}
"""

import json
import os
import re
import subprocess
import tempfile
from typing import Any
from pathlib import Path

import pymysql
from dotenv import load_dotenv
from anthropic import Anthropic
from anthropic.types import TextBlock

load_dotenv()


class MetricsCalculator:
    """统计指标计算器"""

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
        """建立数据库连接"""
        try:
            self.conn = pymysql.connect(
                host=self.db_config["host"],
                port=self.db_config["port"],
                user=self.db_config["user"],
                password=self.db_config["password"],
                database=self.db_config["database"] if self.db_config["database"] else None,
                charset='utf8mb4',
                cursorclass=pymysql.cursors.DictCursor
            )
        except pymysql.Error as e:
            raise ConnectionError(f"数据库连接失败: {e}")

    def execute_sql(self, sql: str) -> list[dict]:
        """执行SQL查询"""
        try:
            with self.conn.cursor() as cursor:
                cursor.execute(sql)
                return cursor.fetchall()
        except pymysql.Error as e:
            raise RuntimeError(f"SQL执行失败: {e}")

    def _generate_calculation_code(self, metrics: list[dict], data_sample: list[dict]) -> str:
        """
        使用大模型生成计算代码

        Args:
            metrics: 指标定义列表，如 [{"name": "平均值", "field": "score", "method": "mean"}]
            data_sample: 数据样本

        Returns:
            Python代码字符串
        """
        metrics_json = json.dumps(metrics, ensure_ascii=False, indent=2)
        data_json = json.dumps(data_sample[:5], ensure_ascii=False, indent=2, default=str)

        system_prompt = """你是一个专业的Python数据分析师。
请根据给定的统计指标定义和数据样本，编写Python代码计算这些指标。

要求：
1. 使用标准库（json, statistics）或pandas（如果已安装）
2. 代码必须是一个完整的函数，名为 `calculate_metrics`
3. 函数接收 `data` 参数（数据列表），返回指标结果字典
4. 包含适当的错误处理
5. 只输出代码，不要任何解释

输出格式：
```python
def calculate_metrics(data):
    # 计算逻辑
    return {
        "metrics": [...],
        "data": data  # 保留原始数据
    }
```"""

        user_prompt = f"""请编写计算代码：

统计指标定义：
{metrics_json}

数据样本（前5行）：
{data_json}

请编写calculate_metrics函数。"""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=2048,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}]
        )

        # 提取代码
        code = ""
        for content in response.content:
            if isinstance(content, TextBlock):
                code = content.text.strip()
                break

        # 清理代码
        code = re.sub(r'^```python\s*', '', code)
        code = re.sub(r'^```\s*', '', code)
        code = re.sub(r'\s*```$', '', code)

        return code

    def _execute_code(self, code: str, data: list[dict]) -> dict:
        """安全执行生成的代码"""
        # 创建临时文件执行代码
        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
            f.write(code)
            f.write("\n\n# Execute\n")
            f.write(f"import json\n")
            f.write(f"data = {json.dumps(data, ensure_ascii=False, default=str)}\n")
            f.write("result = calculate_metrics(data)\n")
            f.write("print(json.dumps(result, ensure_ascii=False, default=str))\n")
            temp_path = f.name

        try:
            result = subprocess.run(
                ['python', temp_path],
                capture_output=True,
                text=True,
                timeout=30
            )

            if result.returncode != 0:
                raise RuntimeError(f"代码执行失败: {result.stderr}")

            output = result.stdout.strip()
            return json.loads(output)
        finally:
            os.unlink(temp_path)

    def calculate(self, sql: str, metrics: list[dict]) -> dict:
        """
        计算统计指标

        Args:
            sql: SQL查询语句
            metrics: 指标定义列表

        Returns:
            包含metrics、data、sql的结果字典
        """
        # 1. 执行SQL获取数据
        data = self.execute_sql(sql)

        if not data:
            return {
                "metrics": [],
                "data": [],
                "sql": sql,
                "error": "No data returned from SQL"
            }

        # 2. 生成计算代码
        code = self._generate_calculation_code(metrics, data)

        # 3. 执行代码
        result = self._execute_code(code, data)

        # 4. 组装结果
        return {
            "metrics": result.get("metrics", []),
            "data": result.get("data", data),
            "sql": sql,
            "code": code
        }

    def close(self):
        """关闭数据库连接"""
        if self.conn:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


def main():
    """命令行入口"""
    import sys

    if len(sys.argv) < 3:
        print("Usage: python metrics_calculator.py '<sql>' '<metrics_json>'")
        print("Example:")
        print('  python metrics_calculator.py \'SELECT * FROM users\' \'[{"name":"总数","field":"id","method":"count"}]\'')
        sys.exit(1)

    sql = sys.argv[1]
    metrics = json.loads(sys.argv[2])

    with MetricsCalculator() as calc:
        result = calc.calculate(sql, metrics)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
