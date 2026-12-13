from arya.tools.registry._args import text


async def run_command(args: dict) -> str:
    from arya.tools.os_tools import run_command as run

    return await run(command=text(args, "command", "command"))


TOOL = {
    "name": "run_command",
    "description": (
        "Run a read-only Windows diagnostic command and return its output. "
        "Only these commands are allowed: dir, echo, whoami, systeminfo, "
        "ipconfig, ping, tasklist, where, hostname, ver, date, time, type, "
        "tree, vol, netstat, driverquery. No shell operators (&, |, ;, <, >)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "The Windows terminal command to run",
            },
        },
        "required": ["command"],
    },
    "handler": run_command,
    "danger": "safe",          # only an allow-list of read-only commands (arya/tools/os_tools.py)
}
