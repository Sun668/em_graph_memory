"""Bound transient ES transport failures without changing model requests."""
import json
from pathlib import Path
import threading
import time

from openai import APIConnectionError, APITimeoutError, InternalServerError, RateLimitError

MAX_ATTEMPTS = 10
_LOG_LOCK = threading.Lock()


def create_with_retry(create, *, retry_log, **request):
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return create(**request)
        except (APIConnectionError, APITimeoutError, InternalServerError, RateLimitError) as error:
            delay = min(20, 2 ** (attempt - 1))
            record = {'attempt': attempt, 'max_attempts': MAX_ATTEMPTS,
                      'error_type': type(error).__name__, 'will_retry': attempt < MAX_ATTEMPTS,
                      'wait_seconds': delay if attempt < MAX_ATTEMPTS else 0,
                      'billing': 'failed request usage unknown; successful responses recorded separately'}
            with _LOG_LOCK:
                path = Path(retry_log)
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('a') as handle:
                    handle.write(json.dumps(record) + '\n')
            if attempt == MAX_ATTEMPTS:
                raise
            time.sleep(delay)
