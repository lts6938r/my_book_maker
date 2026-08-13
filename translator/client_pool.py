from itertools import cycle
from threading import Lock

from openai import OpenAI


class ClientPool:
    def __init__(self, clients_config):
        """
        Initialize the client pool with a list of client configurations.

        Args:
            clients_config (list): A list of dictionaries, each containing 'api_key', 'base_url', and 'model'.
        """
        self.clients = [
            {
                "client": OpenAI(api_key=config["api_key"], base_url=config["base_url"]),
                "model": config.get("model", "xxx"),  # Default to gpt-3.5-turbo if no model is specified
            }
            for config in clients_config
        ]
        self.client_cycle = cycle(self.clients)  # Create a round-robin cycle of clients
        self.lock = Lock()

    def get_client(self):
        """
        Get the next client and its associated model in the pool in a thread-safe manner.
        Returns:
            dict: A dictionary containing the client and its associated model.
        """
        with self.lock:
            return next(self.client_cycle)