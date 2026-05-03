"""
自然语言转SQL查询工具
功能：将自然语言问题转换为SQL并查询本地MySQL数据库
"""

import os
import json
import re
from typing import List, Dict, Any, Optional
from dataclasses import dataclass

import pymysql
from anthropic import Anthropic
from anthropic.types import TextBlock
from dotenv import load_dotenv

# 加载环境变量
load_dotenv()


@dataclass
class DatabaseConfig:
    """数据库配置"""
    host: str = "localhost"
    port: int = 3306
    user: str = "root"
    password: str = ""
    database: str = ""


class NL2SQL:
    """自然语言转SQL执行器"""

    def __init__(
        self,
        db_config: Optional[DatabaseConfig] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None
    ):
        """
        初始化NL2SQL执行器

        Args:
            db_config: 数据库配置，默认为环境变量或本地配置
            base_url: API基础URL，默认从环境变量读取
            api_key: API密钥，默认从环境变量读取
            model: 模型ID，默认从环境变量读取
        """
        # 数据库配置
        self.db_config = db_config or DatabaseConfig(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", "3306")),
            user=os.getenv("DB_USER", "root"),
            password=os.getenv("DB_PASSWORD", ""),
            database=os.getenv("DB_NAME", "")
        )

        # 大模型配置
        self.base_url = base_url or os.getenv("ANTHROPIC_BASE_URL")
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
        self.model = model or os.getenv("MODEL_ID", "claude-sonnet-4-6")

        # 初始化Anthropic客户端
        if self.base_url:
            self.client = Anthropic(
                base_url=self.base_url,
                api_key=self.api_key
            )
        else:
            self.client = Anthropic(api_key=self.api_key)

        # 连接数据库
        self.conn = None
        self.cursor = None
        self._connect_db()

        # 缓存数据库结构信息
        self._schema_info: Optional[str] = None

    def _connect_db(self):
        """建立数据库连接"""
        try:
            self.conn = pymysql.connect(
                host=self.db_config.host,
                port=self.db_config.port,
                user=self.db_config.user,
                password=self.db_config.password,
                database=self.db_config.database if self.db_config.database else None,
                charset='utf8mb4',
                cursorclass=pymysql.cursors.DictCursor
            )
            self.cursor = self.conn.cursor()
        except pymysql.Error as e:
            raise ConnectionError(f"数据库连接失败: {e}")

    def _get_schema_info(self) -> str:
        """获取数据库结构信息，用于提示大模型"""
        if self._schema_info is not None:
            return self._schema_info

        schema_parts = []

        try:
            # 获取所有表
            if self.db_config.database:
                self.cursor.execute("""
                    SELECT TABLE_NAME, TABLE_COMMENT
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_SCHEMA = %s
                """, (self.db_config.database,))
            else:
                self.cursor.execute("""
                    SELECT TABLE_NAME, TABLE_COMMENT
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_SCHEMA = DATABASE()
                """)

            tables = self.cursor.fetchall()

            for table in tables:
                table_name = table['TABLE_NAME']
                table_comment = table['TABLE_COMMENT'] or ''

                # 获取表列信息
                self.cursor.execute("""
                    SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT
                    FROM INFORMATION_SCHEMA.COLUMNS
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s
                """, (table_name,))

                columns = self.cursor.fetchall()

                schema_parts.append(f"\n表名: {table_name}")
                if table_comment:
                    schema_parts.append(f"表注释: {table_comment}")
                schema_parts.append("列信息:")

                for col in columns:
                    col_info = f"  - {col['COLUMN_NAME']}: {col['DATA_TYPE']}"
                    if col['IS_NULLABLE'] == 'NO':
                        col_info += " NOT NULL"
                    if col['COLUMN_COMMENT']:
                        col_info += f" 注释:{col['COLUMN_COMMENT']}"
                    schema_parts.append(col_info)

        except pymysql.Error as e:
            schema_parts.append(f"获取数据库结构失败: {e}")

        self._schema_info = "\n".join(schema_parts)
        return self._schema_info

    def _generate_sql(self, natural_language: str) -> str:
        """
        使用大模型将自然语言转换为SQL

        Args:
            natural_language: 用户的自然语言问题

        Returns:
            生成的SQL语句
        """
        schema_info = self._get_schema_info()

        system_prompt = """你是一个专业的SQL专家。你的任务是将自然语言问题转换为精确的SQL查询语句。

请遵循以下规则：
1. 只返回SQL语句本身，不要包含任何解释、注释或markdown格式
2. 使用标准SQL语法，兼容MySQL
3. 如果问题模糊或缺少必要信息，请做出合理的假设
4. 查询应该安全，避免SQL注入风险（使用参数化查询）
5. 根据问题意图选择正确的查询类型（SELECT/INSERT/UPDATE/DELETE等）
6. 对于聚合查询，合理使用GROUP BY和聚合函数

数据库结构信息：
"""

        user_prompt = f"请将以下自然语言问题转换为SQL查询：\n\n问题：{natural_language}\n\n只返回SQL语句，不要其他内容。"

        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=2048,
                system=system_prompt + schema_info,
                messages=[
                    {"role": "user", "content": user_prompt}
                ]
            )
            print(f"schema_info: {schema_info}")
            print(f"response: {response}")
            # 只提取 TextBlock 的内容，跳过 ThinkingBlock
            sql = None
            for content in response.content:
                if isinstance(content, TextBlock):
                    sql = content.text.strip()
                    break

            if sql is None:
                raise RuntimeError("未找到 TextBlock 内容")

            # 清理SQL（移除markdown代码块等）
            sql = re.sub(r'^```sql\s*', '', sql)
            sql = re.sub(r'^```\s*', '', sql)
            sql = re.sub(r'\s*```$', '', sql)
            sql = sql.strip()

            return sql

        except Exception as e:
            raise RuntimeError(f"生成SQL失败: {e}")

    def execute(self, natural_language: str) -> List[Dict[str, Any]]:
        """
        执行自然语言查询

        Args:
            natural_language: 自然语言问题

        Returns:
            查询结果的字典列表
        """
        # 生成SQL
        sql = self._generate_sql(natural_language)
        print(f"\n[生成的SQL] {sql}\n")

        # 执行SQL
        try:
            self.cursor.execute(sql)

            # 如果是SELECT查询，返回结果
            if sql.strip().upper().startswith("SELECT"):
                results = self.cursor.fetchall()
                return list(results)
            else:
                # 对于INSERT/UPDATE/DELETE，提交并返回影响行数
                self.conn.commit()
                return [{"affected_rows": self.cursor.rowcount}]

        except pymysql.Error as e:
            self.conn.rollback()
            raise RuntimeError(f"SQL执行失败: {e}")

    def close(self):
        """关闭数据库连接"""
        if self.cursor:
            self.cursor.close()
        if self.conn:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


def main():
    """命令行交互示例"""
    print("=" * 60)
    print("自然语言转SQL查询工具")
    print("=" * 60)
    print("\n请输入你的自然语言问题（输入 'quit' 退出）：\n")

    with NL2SQL() as nl2sql:
        while True:
            try:
                query = input("> ").strip()

                if not query:
                    continue

                if query.lower() in ('quit', 'exit', 'q'):
                    print("再见！")
                    break

                # 执行查询
                results = nl2sql.execute(query)

                # 输出结果
                print("\n[查询结果]")
                print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
                print("\n" + "-" * 60 + "\n")

            except KeyboardInterrupt:
                print("\n再见！")
                break
            except Exception as e:
                print(f"\n[错误] {e}\n")


if __name__ == "__main__":
    main()
