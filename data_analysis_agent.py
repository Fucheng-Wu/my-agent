#!/usr/bin/env python3
"""
data_analysis_agent.py - 完整的数据分析智能体

功能模块：
1. NL2SQL: 理解用户意图，生成并执行SQL
2. 指标计算: 生成代码执行，输出结构化JSON
3. 基础工具: bash, read, write, edit, todo, task, compact

新增工具：
- nl2sql: 自然语言转SQL并执行
- calculate_metrics: 统计指标计算
"""

import json
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from anthropic import Anthropic
from dotenv import load_dotenv

load_dotenv(override=True)

if os.getenv("ANTHROPIC_BASE_URL"):
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)

WORKDIR = Path.cwd()

# 初始化Anthropic客户端
base_url = os.getenv("ANTHROPIC_BASE_URL")
api_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
client = Anthropic(
    base_url=base_url,
    api_key=api_key
) if base_url else Anthropic(api_key=api_key)

MODEL = os.environ.get("MODEL_ID", "claude-sonnet-4-6")

# ============ 配置常量 ============
PLAN_REMINDER_INTERVAL = 3
CONTEXT_LIMIT = 50000
KEEP_RECENT_TOOL_RESULTS = 3
PERSIST_THRESHOLD = 30000
PREVIEW_CHARS = 2000
TRANSCRIPT_DIR = WORKDIR / ".transcripts"
TOOL_RESULTS_DIR = WORKDIR / ".task_outputs" / "tool-results"

SYSTEM = f"""You are a data analysis agent at {WORKDIR}.
Use the todo tool for multi-step work.
Use the nl2sql tool to execute natural language SQL queries.
Use the calculate_metrics tool to compute statistical metrics.
Use the compact tool if the conversation gets too long.
Keep exactly one step in_progress when a task has multiple steps.
Refresh the plan as work advances."""

SUBAGENT_SYSTEM = f"You are a coding subagent at {WORKDIR}. Complete the given task, then summarize your findings."


# ============ 数据结构 ============
@dataclass
class PlanItem:
    content: str
    status: str = "pending"
    active_form: str = ""


@dataclass
class PlanningState:
    items: list[PlanItem] = field(default_factory=list)
    rounds_since_update: int = 0


@dataclass
class CompactState:
    has_compacted: bool = False
    last_summary: str = ""
    recent_files: list[str] = field(default_factory=list)


# ============ Todo管理器 ============
class TodoManager:
    def __init__(self):
        self.state = PlanningState()

    def update(self, items: list) -> str:
        if len(items) > 12:
            raise ValueError("Keep the session plan short (max 12 items)")

        normalized = []
        in_progress_count = 0
        for index, raw_item in enumerate(items):
            content = str(raw_item.get("content", "")).strip()
            status = str(raw_item.get("status", "pending")).lower()
            active_form = str(raw_item.get("activeForm", "")).strip()

            if not content:
                raise ValueError(f"Item {index}: content required")
            if status not in {"pending", "in_progress", "completed"}:
                raise ValueError(f"Item {index}: invalid status '{status}'")
            if status == "in_progress":
                in_progress_count += 1

            normalized.append(PlanItem(
                content=content,
                status=status,
                active_form=active_form,
            ))

        if in_progress_count > 1:
            raise ValueError("Only one plan item can be in_progress")

        self.state.items = normalized
        self.state.rounds_since_update = 0
        return self.render()

    def note_round_without_update(self) -> None:
        self.state.rounds_since_update += 1

    def reminder(self) -> str | None:
        if not self.state.items:
            return None
        if self.state.rounds_since_update < PLAN_REMINDER_INTERVAL:
            return None
        return "<reminder>Refresh your current plan before continuing.</reminder>"

    def render(self) -> str:
        if not self.state.items:
            return "No session plan yet."

        lines = []
        for item in self.state.items:
            marker = {
                "pending": "[ ]",
                "in_progress": "[>]",
                "completed": "[x]",
            }[item.status]
            line = f"{marker} {item.content}"
            if item.status == "in_progress" and item.active_form:
                line += f" ({item.active_form})"
            lines.append(line)

        completed = sum(1 for item in self.state.items if item.status == "completed")
        lines.append(f"\n({completed}/{len(self.state.items)} completed)")
        return "\n".join(lines)


TODO = TodoManager()


# ============ 辅助函数 ============
def safe_path(path_str: str) -> Path:
    path = (WORKDIR / path_str).resolve()
    if not path.is_relative_to(WORKDIR):
        raise ValueError(f"Path escapes workspace: {path_str}")
    return path


def track_recent_file(state: CompactState, path: str) -> None:
    if path in state.recent_files:
        state.recent_files.remove(path)
    state.recent_files.append(path)
    if len(state.recent_files) > 5:
        state.recent_files[:] = state.recent_files[-5:]


def estimate_context_size(messages: list) -> int:
    return len(str(messages))


def persist_large_output(tool_use_id: str, output: str) -> str:
    if len(output) <= PERSIST_THRESHOLD:
        return output

    TOOL_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stored_path = TOOL_RESULTS_DIR / f"{tool_use_id}.txt"
    if not stored_path.exists():
        stored_path.write_text(output, encoding='utf-8')

    preview = output[:PREVIEW_CHARS]
    rel_path = stored_path.relative_to(WORKDIR)
    return (
        "<persisted-output>\n"
        f"Full output saved to: {rel_path}\n"
        "Preview:\n"
        f"{preview}\n"
        "</persisted-output>"
    )


def collect_tool_result_blocks(messages: list) -> list[tuple[int, int, dict]]:
    blocks = []
    for message_index, message in enumerate(messages):
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, list):
            continue
        for block_index, block in enumerate(content):
            if isinstance(block, dict) and block.get("type") == "tool_result":
                blocks.append((message_index, block_index, block))
    return blocks


def micro_compact(messages: list) -> list:
    tool_results = collect_tool_result_blocks(messages)
    if len(tool_results) <= KEEP_RECENT_TOOL_RESULTS:
        return messages

    for _, _, block in tool_results[:-KEEP_RECENT_TOOL_RESULTS]:
        content = block.get("content", "")
        if not isinstance(content, str) or len(content) <= 120:
            continue
        block["content"] = "[Earlier tool result compacted. Re-run the tool if you need full detail.]"
    return messages


def write_transcript(messages: list) -> Path:
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    path = TRANSCRIPT_DIR / f"transcript_{int(time.time())}.jsonl"
    with path.open("w", encoding='utf-8') as handle:
        for message in messages:
            handle.write(json.dumps(message, default=str) + "\n")
    return path


def summarize_history(messages: list) -> str:
    conversation = json.dumps(messages, default=str)[:80000]
    prompt = (
        "Summarize this coding-agent conversation so work can continue.\n"
        "Preserve:\n"
        "1. The current goal\n"
        "2. Important findings and decisions\n"
        "3. Files read or changed\n"
        "4. Remaining work\n"
        "5. User constraints and preferences\n"
        "Be compact but concrete.\n\n"
        f"{conversation}"
    )
    response = client.messages.create(
        model=MODEL,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=2000,
    )
    return response.content[0].text.strip()


def compact_history(messages: list, state: CompactState, focus: str | None = None) -> list:
    transcript_path = write_transcript(messages)
    print(f"[transcript saved: {transcript_path}]")

    summary = summarize_history(messages)
    if focus:
        summary += f"\n\nFocus to preserve next: {focus}"
    if state.recent_files:
        recent_lines = "\n".join(f"- {path}" for path in state.recent_files)
        summary += f"\n\nRecent files to reopen if needed:\n{recent_lines}"

    state.has_compacted = True
    state.last_summary = summary

    return [{
        "role": "user",
        "content": (
            "This conversation was compacted so the agent can continue working.\n\n"
            f"{summary}"
        ),
    }]


# ============ 基础工具函数 ============
def run_bash(command: str, tool_use_id: str) -> str:
    dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]
    if any(d in command for d in dangerous):
        return "Error: Dangerous command blocked"
    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=WORKDIR,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"
    except (FileNotFoundError, OSError) as e:
        return f"Error: {e}"

    output = (result.stdout + result.stderr).strip() or "(no output)"
    return persist_large_output(tool_use_id, output)


def run_read(path: str, tool_use_id: str, state: CompactState, limit: int = None) -> str:
    try:
        track_recent_file(state, path)
        lines = safe_path(path).read_text(encoding='utf-8').splitlines()
        if limit and limit < len(lines):
            lines = lines[:limit] + [f"... ({len(lines) - limit} more)"]
        output = "\n".join(lines)
        return persist_large_output(tool_use_id, output)
    except Exception as e:
        return f"Error: {e}"


def run_write(path: str, content: str) -> str:
    try:
        fp = safe_path(path)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding='utf-8')
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        return f"Error: {e}"


def run_edit(path: str, old_text: str, new_text: str) -> str:
    try:
        fp = safe_path(path)
        content = fp.read_text(encoding='utf-8')
        if old_text not in content:
            return f"Error: Text not found in {path}"
        fp.write_text(content.replace(old_text, new_text, 1), encoding='utf-8')
        return f"Edited {path}"
    except Exception as e:
        return f"Error: {e}"


# ============ 子代理 ============
def run_subagent(prompt: str) -> str:
    """Spawn a child agent with fresh messages=[]."""
    child_tools = [
        {
            "name": "bash",
            "description": "Run a shell command.",
            "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        },
        {
            "name": "read_file",
            "description": "Read file contents.",
            "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["path"]},
        },
        {
            "name": "write_file",
            "description": "Write content to file.",
            "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]},
        },
        {
            "name": "edit_file",
            "description": "Replace exact text in file.",
            "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}}, "required": ["path", "old_text", "new_text"]},
        },
    ]

    tool_handlers = {
        "bash": lambda **kw: run_bash(kw["command"], "child_bash"),
        "read_file": lambda **kw: run_read(kw["path"], "child_read", CompactState(), kw.get("limit")),
        "write_file": lambda **kw: run_write(kw["path"], kw["content"]),
        "edit_file": lambda **kw: run_edit(kw["path"], kw["old_text"], kw["new_text"]),
    }

    sub_messages = [{"role": "user", "content": prompt}]
    for _ in range(30):
        response = client.messages.create(
            model=MODEL,
            system=SUBAGENT_SYSTEM,
            messages=sub_messages,
            tools=child_tools,
            max_tokens=8000,
        )
        sub_messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason != "tool_use":
            break
        results = []
        for block in response.content:
            if block.type == "tool_use":
                handler = tool_handlers.get(block.name)
                output = handler(**block.input) if handler else f"Unknown tool: {block.name}"
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": str(output)[:50000]
                })
        sub_messages.append({"role": "user", "content": results})

    return "".join(b.text for b in response.content if hasattr(b, "text")) or "(no summary)"


# ============ 新增：数据分析专用工具 ============

def run_nl2sql(query: str) -> str:
    """执行自然语言转SQL查询"""
    # 创建临时脚本来执行nl2sql
    temp_script = f'''import sys
sys.path.insert(0, r"{WORKDIR}")
from nl2sql import NL2SQL
import json

try:
    with NL2SQL() as nl2sql:
        sql = nl2sql._generate_sql({repr(query)})
        result = nl2sql.execute({repr(query)})
        output = {{
            "success": True,
            "sql": sql,
            "result": result,
            "row_count": len(result)
        }}
        print(json.dumps(output, ensure_ascii=False, default=str))
except Exception as e:
    output = {{
        "success": False,
        "error": str(e)
    }}
    print(json.dumps(output, ensure_ascii=False))
'''

    try:
        # 使用UTF-8编码写入临时文件
        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False, encoding='utf-8') as f:
            f.write(temp_script)
            temp_path = f.name

        # 设置环境变量确保UTF-8编码
        env = os.environ.copy()
        env['PYTHONIOENCODING'] = 'utf-8'

        process = subprocess.run(
            ['python', temp_path],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
            encoding='utf-8'
        )

        os.unlink(temp_path)

        if process.returncode != 0:
            return f"Error: {process.stderr[:500]}"

        output = process.stdout.strip()
        # 找到JSON输出
        for line in output.split('\n'):
            line = line.strip()
            if line.startswith('{') and line.endswith('}'):
                try:
                    data = json.loads(line)
                    if data.get("success"):
                        return (
                            f"✅ SQL生成成功\n"
                            f"\n📋 SQL语句:\n{data['sql']}\n"
                            f"\n📊 查询结果:\n"
                            f"- 返回行数: {data['row_count']}\n"
                            f"- 数据样本:\n{json.dumps(data['result'][:5], ensure_ascii=False, indent=2, default=str)[:2000]}"
                        )
                    else:
                        return f"❌ 错误: {data.get('error', 'Unknown error')}"
                except json.JSONDecodeError:
                    continue

        return f"Error: Unexpected output format\n{output[:500]}"

    except Exception as e:
        return f"Error: {str(e)}"


def run_calculate_metrics(sql: str, metrics: list) -> str:
    """执行指标计算"""
    # 创建临时脚本来执行metrics_calculator
    temp_script = f'''import sys
sys.path.insert(0, r"{WORKDIR}")
from metrics_calculator import MetricsCalculator
import json

try:
    with MetricsCalculator() as calc:
        result = calc.calculate(
            sql={repr(sql)},
            metrics={metrics}
        )
        print(json.dumps(result, ensure_ascii=False, default=str))
except Exception as e:
    error_result = {{
        "success": False,
        "error": str(e)
    }}
    print(json.dumps(error_result, ensure_ascii=False))
'''

    try:
        # 使用UTF-8编码写入临时文件
        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False, encoding='utf-8') as f:
            f.write(temp_script)
            temp_path = f.name

        # 设置环境变量确保UTF-8编码
        env = os.environ.copy()
        env['PYTHONIOENCODING'] = 'utf-8'

        process = subprocess.run(
            ['python', temp_path],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            encoding='utf-8'
        )

        os.unlink(temp_path)

        if process.returncode != 0:
            return f"Error: {process.stderr[:500]}"

        output = process.stdout.strip()
        try:
            data = json.loads(output)
        except json.JSONDecodeError:
            return f"Error: Invalid JSON output\n{output[:500]}"

        if data.get("success", True):
            metrics_str = "\n".join([
                f"  • {m.get('name', '未知')}: {m.get('value', 'N/A')} {m.get('unit', '')}"
                for m in data.get('metrics', [])
            ])

            return (
                f"✅ 指标计算成功\n"
                f"\n📊 计算指标:\n{metrics_str}\n"
                f"\n📋 生成代码:\n```python\n{data.get('code', 'No code generated')[:500]}...\n```\n"
                f"\n📊 数据样本:\n{json.dumps(data.get('data', [])[:3], ensure_ascii=False, indent=2, default=str)[:1000]}"
            )
        else:
            return f"❌ 错误: {data.get('error', 'Unknown error')}"

    except Exception as e:
        return f"Error: {str(e)}"


# ============ 工具定义 ============
TOOLS = [
    {
        "name": "bash",
        "description": "Run a shell command.",
        "input_schema": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read file contents.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Write content to a file.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace exact text in a file once.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}},
            "required": ["path", "old_text", "new_text"],
        },
    },
    {
        "name": "todo",
        "description": "Rewrite the current session plan for multi-step work.",
        "input_schema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string"},
                            "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]},
                            "activeForm": {"type": "string", "description": "Optional present-continuous label."},
                        },
                        "required": ["content", "status"],
                    },
                },
            },
            "required": ["items"],
        },
    },
    {
        "name": "task",
        "description": "Spawn a subagent with fresh context. It shares the filesystem but not conversation history.",
        "input_schema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "description": {"type": "string", "description": "Short description of the task"},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "compact",
        "description": "Summarize earlier conversation so work can continue in a smaller context.",
        "input_schema": {
            "type": "object",
            "properties": {"focus": {"type": "string"}},
        },
    },
    {
        "name": "nl2sql",
        "description": "自然语言转SQL工具。理解用户意图，针对表结构生成精确的SQL语句并执行，返回SQL和查询结果。",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "用户的自然语言查询，例如：'查询所有用户的积分总和'"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "calculate_metrics",
        "description": "统计指标计算工具。理解统计指标定义，生成Python代码并执行，输出结构化JSON/表格，数字100%准确。",
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": "SQL查询语句，用于获取原始数据"
                },
                "metrics": {
                    "type": "array",
                    "description": "指标定义列表，每个指标包含name, field, method, unit等字段",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "field": {"type": "string"},
                            "method": {"type": "string"},
                            "unit": {"type": "string"}
                        }
                    }
                }
            },
            "required": ["sql", "metrics"]
        }
    }
]


# ============ 工具执行器 ============
def execute_tool(block, state) -> str:
    """执行工具调用"""
    if block.name == "bash":
        return run_bash(block.input["command"], block.id)
    if block.name == "read_file":
        return run_read(block.input["path"], block.id, state, block.input.get("limit"))
    if block.name == "write_file":
        return run_write(block.input["path"], block.input["content"])
    if block.name == "edit_file":
        return run_edit(block.input["path"], block.input["old_text"], block.input["new_text"])
    if block.name == "todo":
        return TODO.update(block.input["items"])
    if block.name == "task":
        desc = block.input.get("description", "subtask")
        prompt = block.input.get("prompt", "")
        return run_subagent(prompt)
    if block.name == "compact":
        return "Compacting conversation..."
    if block.name == "nl2sql":
        return run_nl2sql(block.input["query"])
    if block.name == "calculate_metrics":
        return run_calculate_metrics(block.input["sql"], block.input["metrics"])
    return f"Unknown tool: {block.name}"


# ============ 工具结果提取 ============
def extract_text(content) -> str:
    if not isinstance(content, list):
        return ""
    texts = []
    for block in content:
        text = getattr(block, "text", None)
        if text:
            texts.append(text)
    return "\n".join(texts).strip()


# ============ 主循环 ============
def agent_loop(messages: list, state: CompactState) -> None:
    while True:
        messages[:] = micro_compact(messages)

        if estimate_context_size(messages) > CONTEXT_LIMIT:
            print("[auto compact]")
            messages[:] = compact_history(messages, state)

        response = client.messages.create(
            model=MODEL,
            system=SYSTEM,
            messages=messages,
            tools=TOOLS,
            max_tokens=8000,
        )
        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason != "tool_use":
            return

        results = []
        used_todo = False
        manual_compact = False
        compact_focus = None

        for block in response.content:
            if block.type != "tool_use":
                continue

            output = execute_tool(block, state)

            if block.name == "todo":
                used_todo = True
            elif block.name == "task":
                desc = block.input.get("description", "subtask")
                print(f"> task ({desc}): {block.input.get('prompt', '')[:80]}...")
                print(f"  {str(output)[:200]}")
            else:
                print(f"> {block.name}: {str(output)[:200]}")

            results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": str(output),
            })

            if block.name == "compact":
                manual_compact = True
                compact_focus = (block.input or {}).get("focus")

        messages.append({"role": "user", "content": results})

        if used_todo:
            TODO.state.rounds_since_update = 0
        else:
            TODO.note_round_without_update()
            reminder = TODO.reminder()
            if reminder:
                results.insert(0, {"type": "text", "text": reminder})

        if manual_compact:
            print("[manual compact]")
            messages[:] = compact_history(messages, state, focus=compact_focus)


# ============ 入口 ============
if __name__ == "__main__":
    history = []
    compact_state = CompactState()

    print("=" * 60)
    print("数据分析智能体 - Data Analysis Agent")
    print("=" * 60)
    print("\n功能:")
    print("  - todo: 多步骤任务规划")
    print("  - task: 子代理委托")
    print("  - compact: 上下文压缩")
    print("  - nl2sql: 自然语言转SQL")
    print("  - calculate_metrics: 统计指标计算")
    print("\n输入 'q' 或 Ctrl+C 退出\n")

    while True:
        try:
            query = input("\033[36magent >> \033[0m")
        except (EOFError, KeyboardInterrupt):
            break
        if query.strip().lower() in ("q", "exit", ""):
            break

        history.append({"role": "user", "content": query})
        agent_loop(history, compact_state)

        final_text = extract_text(history[-1]["content"])
        if final_text:
            print(final_text)
        print()
