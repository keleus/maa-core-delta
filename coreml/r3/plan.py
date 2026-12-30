"""Select an official artifact even if the separate delta mirror is still pending."""
import json
import os
import alpha
from ..targets import Target, present


def plan():
    runtime, _ = alpha.latest()
    target = Target(runtime, runtime.commit)
    if os.environ.get("COREML_VERIFY_EXISTING") != "true" and present(target):
        return None
    return target.encode()


if __name__ == "__main__":
    target = plan()
    payload = json.dumps(target, separators=(",", ":"))
    print(payload)
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("target=" + payload, file=output)
        print("needed=" + str(target is not None).lower(), file=output)
