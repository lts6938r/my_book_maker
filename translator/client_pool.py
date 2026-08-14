from itertools import cycle
from threading import Lock

from openai import OpenAI


class ClientPool:

    def __init__(
        self,
        clients_config,
    ):
        self.clients = []

        for index, config in enumerate(
            clients_config
        ):
            key_id = (
                config.get("key_id")
                or f"key-{index}"
            )

            self.clients.append(
                {
                    "key_id": key_id,
                    "client": OpenAI(
                        api_key=config["api_key"],
                        base_url=config["base_url"],
                        max_retries=0,
                    ),
                    "model": config.get(
                        "model",
                        "xxx",
                    ),
                }
            )

        if not self.clients:
            raise ValueError(
                "ClientPool requires at least one client"
            )

        self.client_cycle = cycle(
            self.clients
        )

        self.lock = Lock()

    def get_client(self) -> dict:
        """
        Return one client resource.

        The returned object contains:

            key_id
            client
            model
        """

        with self.lock:
            return next(
                self.client_cycle
            )
