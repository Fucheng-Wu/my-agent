#!/usr/bin/env python3
"""
事故事件数据SQL生成与执行工具
增强版：支持业务规则、约束检查、自动Schema提取
"""

import os
import json
import re
from typing import List, Dict, Any, Optional
from dataclasses import dataclass
from pathlib import Path

import pymysql
from anthropic import Anthropic
from anthropic.types import TextBlock
from dotenv import load_dotenv

load_dotenv()


@dataclass
class DatabaseConfig:
    host: str = "localhost"
    port: int = 3306
    user: str = "root"
    password: str = ""
    database: str = ""


class IncidentNL2SQL:
    def __init__(
        self,
        db_config: Optional[DatabaseConfig] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
    ):
        self.db_config = db_config or DatabaseConfig(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", "3306")),
            user=os.getenv("DB_USER", "root"),
            password=os.getenv("DB_PASSWORD", ""),
            database=os.getenv("DB_NAME", ""),
        )

        self.base_url = base_url or os.getenv("ANTHROPIC_BASE_URL")
        self.api_key = (
            api_key
            or os.getenv("ANTHROPIC_API_KEY")
            or os.getenv("ANTHROPIC_AUTH_TOKEN")
        )
        self.model = model or os.getenv("MODEL_ID", "claude-sonnet-4-6")

        if self.base_url:
            self.client = Anthropic(base_url=self.base_url, api_key=self.api_key)
        else:
            self.client = Anthropic(api_key=self.api_key)

        self.conn = None
        self.cursor = None
        self._connect_db()
        self._schema_info: Optional[str] = None

        self.skill_root = Path(__file__).parent.parent
        self.business_rules = self._load_reference("business_rules.md")
        self.query_constraints = self._load_reference("query_constraints.md")
        self.few_shot_examples = self._load_reference("few_shot_examples.md")

    def _load_reference(self, filename: str) -> str:
        ref_path = self.skill_root / "references" / filename
        if ref_path.exists():
            return ref_path.read_text(encoding="utf-8")
        return ""

    def _connect_db(self):
        try:
            self.conn = pymysql.connect(
                host=self.db_config.host,
                port=self.db_config.port,
                user=self.db_config.user,
                password=self.db_config.password,
                database=self.db_config.database if self.db_config.database else None,
                charset="utf8mb4",
                cursorclass=pymysql.cursors.DictCursor,
            )
            self.cursor = self.conn.cursor()
        except pymysql.Error as e:
            raise ConnectionError(f"数据库连接失败: {e}")

    def _get_schema_info(self) -> str:
        if self._schema_info is not None:
            return self._schema_info

        schema_parts = []
        try:
            if self.db_config.database:
                self.cursor.execute(
                    """
                    SELECT TABLE_NAME, TABLE_COMMENT
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_SCHEMA = %s
                """,
                    (self.db_config.database,),
                )
            else:
                self.cursor.execute("""
                    SELECT TABLE_NAME, TABLE_COMMENT
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_SCHEMA = DATABASE()
                """)

            tables = self.cursor.fetchall()

            for table in tables:
                table_name = table["TABLE_NAME"]
                table_comment = table["TABLE_COMMENT"] or ""

                self.cursor.execute(
                    """
                    SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT
                    FROM INFORMATION_SCHEMA.COLUMNS
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s
                """,
                    (table_name,),
                )

                columns = self.cursor.fetchall()

                schema_parts.append(f"\n表名: {table_name}")
                if table_comment:
                    schema_parts.append(f"表注释: {table_comment}")
                schema_parts.append("列信息:")

                for col in columns:
                    col_info = f"  - {col['COLUMN_NAME']}: {col['DATA_TYPE']}"
                    if col["IS_NULLABLE"] == "NO":
                        col_info += " NOT NULL"
                    if col["COLUMN_COMMENT"]:
                        col_info += f" 注释:{col['COLUMN_COMMENT']}"
                    schema_parts.append(col_info)

        except pymysql.Error as e:
            schema_parts.append(f"获取数据库结构失败: {e}")

        self._schema_info = "\n".join(schema_parts)
        return self._schema_info

    def _validate_sql(self, sql: str) -> tuple[bool, str]:
        sql_upper = sql.strip().upper()

        forbidden_keywords = [
            "DROP",
            "TRUNCATE",
            "DELETE",
            "UPDATE",
            "INSERT",
            "ALTER",
            "CREATE",
        ]
        for keyword in forbidden_keywords:
            if keyword in sql_upper:
                return False, f"禁止使用 {keyword} 操作"

        if not sql_upper.startswith("SELECT"):
            return False, "只允许 SELECT 查询"

        if "LIMIT" not in sql_upper:
            sql = sql.rstrip(";") + " LIMIT 1000"

        return True, sql

    def _generate_sql(self, natural_language: str) -> str:
        schema_info = self._get_schema_info()

        system_prompt = f"""你是一个专业的动力电池工厂事故事件数据分析SQL专家。

请遵循以下规则生成SQL：
1. 只返回SQL语句本身，不要包含任何解释、注释或markdown格式
2. 使用标准MySQL语法
3. 只生成SELECT查询，禁止任何修改数据的操作
4. 查询结果不超过1000行（自动添加LIMIT）
5. 日期字段使用正确的日期函数
6. 对于NULL值使用合适的处理方式

【数据库结构信息】
{schema_info}

【业务规则映射】
{self.business_rules or "无额外业务规则"}

【查询边界约束】
{self.query_constraints or "默认约束：只允许SELECT查询，结果不超过1000行"}

【Few-shot示例】
{self.few_shot_examples or "无示例"}
"""

        user_prompt = f"请将以下自然语言问题转换为SQL查询：\n\n问题：{natural_language}\n\n只返回SQL语句，不要其他内容。"

        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=2048,
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}],
            )

            sql = None
            for content in response.content:
                if isinstance(content, TextBlock):
                    sql = content.text.strip()
                    break

            if sql is None:
                raise RuntimeError("未找到 TextBlock 内容")

            sql = re.sub(r"^```sql\s*", "", sql)
            sql = re.sub(r"^```\s*", "", sql)
            sql = re.sub(r"\s*```$", "", sql)
            sql = sql.strip()

            is_valid, validated_sql = self._validate_sql(sql)
            if not is_valid:
                raise RuntimeError(f"SQL安全检查失败: {validated_sql}")

            return validated_sql

        except Exception as e:
            raise RuntimeError(f"生成SQL失败: {e}")

    def execute(self, natural_language: str) -> Dict[str, Any]:
        sql = self._generate_sql(natural_language)

        try:
            self.cursor.execute(sql)
            results = self.cursor.fetchall()

            schema = []
            if self.cursor.description:
                for desc in self.cursor.description:
                    schema.append(
                        {"name": desc[0], "type": desc[1], "nullable": desc[6]}
                    )

            return {
                "success": True,
                "sql": sql,
                "data": list(results),
                "schema": schema,
                "row_count": len(results),
            }

        except pymysql.Error as e:
            return {
                "success": False,
                "sql": sql,
                "error": str(e),
                "data": [],
                "schema": [],
                "row_count": 0,
            }

    def close(self):
        if self.cursor:
            self.cursor.close()
        if self.conn:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
