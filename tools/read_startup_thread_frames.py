"""Pure stdlib stack observation for synthetic read-action fixture diagnostics."""
import os
from pathlib import Path
import sys


def startup_thread_frames():
    """Bounded fixture-only stacks, no paths, thread IDs, values or source text."""
    result=[]
    root=Path(os.path.abspath(__file__)).parent.parent
    for frame in sys._current_frames().values():
        chain=[]
        relevant=False
        while frame is not None:
            code=frame.f_code
            try:
                relative=Path(os.path.abspath(code.co_filename)).relative_to(root)
            except (OSError,ValueError):
                relative=None
            if relative is not None and relative.parts[0] in ("awqm","tools"):
                label=relative.as_posix()
                relevant=True
            else:
                label="external:"+Path(code.co_filename).name if code.co_filename.endswith(".py") else "external"
            chain.append((label,code.co_name,frame.f_lineno))
            frame=frame.f_back
        if relevant and len(result)<32:
            result.append(chain[:20])
    return result
