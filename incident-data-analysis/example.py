#!/usr/bin/env python3
"""
事故事件数据分析 - 使用示例
"""

import json
from scripts import IncidentAnalyzer


def main():
    print("=" * 60)
    print("事故事件数据分析工具")
    print("=" * 60)

    # 示例查询
    questions = [
        "最近30天各类型事故数量统计",
        "按严重程度统计最近3个月的事故趋势",
        "各部门事故数量排名",
    ]

    with IncidentAnalyzer() as analyzer:
        for i, question in enumerate(questions, 1):
            print(f"\n\n{'=' * 60}")
            print(f"查询 {i}: {question}")
            print("=" * 60)

            result = analyzer.analyze(question)

            if "error" in result:
                print(f"\n错误: {result['error']}")
                continue

            print(f"\n[SQL语句]")
            print(result["sql"])

            print(f"\n[核心指标]")
            for metric in result["metrics"]:
                print(
                    f"  - {metric.get('name')}: {metric.get('value')} {metric.get('unit', '')}"
                )

            print(f"\n[分析报告]")
            print(result["report"])

            # 保存完整结果到文件
            output_file = f"result_{i}.json"
            with open(output_file, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2, default=str)
            print(f"\n完整结果已保存到: {output_file}")


if __name__ == "__main__":
    main()
