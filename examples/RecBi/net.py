"""Actor-Critic (A2C) neural network for RecBi mutation class selection.

Architecture follows the original RecBi paper:
  - Actor  branch: state(N_S) -> 20 -> N_A logits
  - Critic branch: state(N_S) -> 15 -> 1 value estimate
"""

from __future__ import annotations

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.distributions import Categorical

# Number of mutation classes and state dimensions
N_S = 11
N_A = 11


def v_wrap(np_array: np.ndarray) -> torch.Tensor:
    """Wrap a numpy array as a float32 tensor."""
    return torch.from_numpy(np_array).float()


class Net(nn.Module):
    """Advantage Actor-Critic network."""

    def __init__(self, n_s: int = N_S, n_a: int = N_A):
        super().__init__()
        # Actor (policy) head
        self.actor_fc1 = nn.Linear(n_s, 20)
        self.actor_out = nn.Linear(20, n_a)
        # Critic (value) head
        self.critic_fc1 = nn.Linear(n_s, 15)
        self.critic_out = nn.Linear(15, 1)
        self._init_weights()

    def _init_weights(self):
        for m in self.modules():
            if isinstance(m, nn.Linear):
                nn.init.normal_(m.weight, mean=0.0, std=0.1)
                nn.init.constant_(m.bias, 0.0)

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        # Actor branch
        a = F.relu(self.actor_fc1(x))
        logits = self.actor_out(a)
        # Critic branch
        c = F.relu(self.critic_fc1(x))
        value = self.critic_out(c)
        return logits, value

    def choose_action(
        self,
        state: torch.Tensor,
        available: list[int] | None = None,
    ) -> int:
        """Sample an action from the policy distribution.

        Args:
            state: Current state tensor.
            available: Optional list of valid action indices. If provided,
                actions not in this list are masked to probability 0.
        """
        self.eval()
        with torch.no_grad():
            logits, _ = self.forward(state)
        if available is not None:
            mask = torch.full_like(logits, float("-inf"))
            for idx in available:
                mask[0, idx] = 0.0
            logits = logits + mask
        prob = F.softmax(logits, dim=1)
        m = Categorical(prob)
        action = m.sample()
        return action.item()

    def loss_func(
        self,
        states: torch.Tensor,
        actions: torch.Tensor,
        v_targets: torch.Tensor,
    ) -> torch.Tensor:
        """Compute combined actor-critic loss."""
        self.train()
        logits, values = self.forward(states)
        td = v_targets - values
        # Critic loss: MSE on value prediction
        critic_loss = td.pow(2)
        # Actor loss: policy gradient with advantage
        probs = F.softmax(logits, dim=1)
        m = Categorical(probs)
        log_probs = m.log_prob(actions)
        actor_loss = -log_probs * td.detach()
        return (critic_loss + actor_loss).mean()
