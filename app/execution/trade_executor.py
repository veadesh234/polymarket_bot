"""Trade execution against the Polymarket CLOB on Polygon.

Responsibilities (the spec's execution requirements):

* USDC balance + native gas (POL/MATIC) checks via web3.py.
* Gas-price ceiling enforcement (``max_gas_price_gwei``).
* Limit-order placement with slippage protection via py-clob-client.
* Order-status polling until a terminal state, with a timeout.
* Persisting an ``executions`` row for every attempt.

The on-chain / CLOB clients are imported lazily and built on first use, so the
module imports cleanly without web3 / py-clob-client installed and the executor
can be constructed even when credentials are absent (``execute`` then fails
preflight gracefully). The pure helpers and the ``execute`` orchestration are
unit-tested; the live client calls are isolated in small overridable methods
(``check_balances``, ``check_gas_price``, ``_place_order``, ``_poll_order``) so
tests can substitute fakes.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass

from app.config import get_settings
from app.database import session_scope
from app.logger import get_logger
from app.models import (
    Execution,
    ExecutionMode,
    ExecutionStatus,
    OrderType,
    Side,
)
from app.schemas import ExecutionResult, TradeCommand
from app.utils import clamp

log = get_logger("executor")

# Minimal ERC-20 ABI fragment for balance/decimals lookups.
_ERC20_ABI = [
    {
        "constant": True,
        "inputs": [{"name": "_owner", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "balance", "type": "uint256"}],
        "type": "function",
    },
    {
        "constant": True,
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "type": "function",
    },
]

# CLOB order statuses -> our ExecutionStatus.
_STATUS_MAP = {
    "matched": ExecutionStatus.MATCHED,
    "filled": ExecutionStatus.FILLED,
    "live": ExecutionStatus.OPEN,
    "open": ExecutionStatus.OPEN,
    "delayed": ExecutionStatus.PENDING,
    "unmatched": ExecutionStatus.OPEN,
    "cancelled": ExecutionStatus.CANCELLED,
    "canceled": ExecutionStatus.CANCELLED,
}


# ---------------------------------------------------------------- pure helpers
def round_to_tick(price: float, tick: float, up: bool) -> float:
    n = price / tick
    stepped = math.ceil(n) if up else math.floor(n)
    return stepped * tick


def limit_price_with_slippage(
    side: Side, reference_price: float, slippage: float, tick: float = 0.001
) -> float:
    """Slippage-protected limit price.

    BUY: willing to pay up to ``ref * (1 + slippage)`` (rounded up to a tick).
    SELL: willing to receive down to ``ref * (1 - slippage)`` (rounded down).
    Clamped to ``(tick, 1 - tick)`` since prices live in ``(0, 1)``.
    """
    if side == Side.BUY:
        raw = reference_price * (1.0 + slippage)
        price = round_to_tick(raw, tick, up=True)
    else:
        raw = reference_price * (1.0 - slippage)
        price = round_to_tick(raw, tick, up=False)
    return clamp(price, tick, 1.0 - tick)


def shares_from_usd(size_usd: float, price: float) -> float:
    if price <= 0:
        return 0.0
    return size_usd / price


def is_gas_ok(gas_price_gwei: float, max_gwei: float) -> bool:
    return gas_price_gwei <= max_gwei


def check_balance_sufficient(
    usdc_balance: float,
    native_balance: float,
    required_usdc: float,
    min_native: float,
) -> tuple[bool, str | None]:
    if native_balance < min_native:
        return False, f"insufficient gas: {native_balance:.4f} < {min_native}"
    if usdc_balance < required_usdc:
        return False, f"insufficient USDC: {usdc_balance:.2f} < {required_usdc:.2f}"
    return True, None


@dataclass
class OrderAck:
    order_id: str | None
    status: str


@dataclass
class OrderState:
    status: str
    fill_price: float | None = None
    filled_size: float | None = None


# --------------------------------------------------------------- the executor
class TradeExecutor:
    def __init__(self, mode: ExecutionMode = ExecutionMode.MANUAL) -> None:
        self.settings = get_settings()
        self.mode = mode
        self._w3 = None
        self._clob = None

    # -- lazy clients -------------------------------------------------------
    def _web3(self):
        if self._w3 is None:
            from web3 import Web3  # lazy import

            self._w3 = Web3(Web3.HTTPProvider(self.settings.polygon_rpc_url))
        return self._w3

    def _clob_client(self):
        if self._clob is None:
            from py_clob_client.client import ClobClient  # lazy import

            s = self.settings
            client = ClobClient(
                s.clob_api_url,
                key=s.wallet_private_key.get_secret_value(),
                chain_id=s.chain_id,
                signature_type=s.polymarket_signature_type,
                funder=s.polymarket_funder_address or None,
            )
            if s.polymarket_api_key:
                from py_clob_client.clob_types import ApiCreds

                client.set_api_creds(
                    ApiCreds(
                        api_key=s.polymarket_api_key,
                        api_secret=s.polymarket_api_secret,
                        api_passphrase=s.polymarket_api_passphrase,
                    )
                )
            self._clob = client
        return self._clob

    # -- on-chain checks (overridable) -------------------------------------
    async def check_gas_price(self) -> float:
        """Current Polygon gas price in gwei."""
        w3 = self._web3()
        wei = await asyncio.to_thread(lambda: w3.eth.gas_price)
        return wei / 1e9

    async def check_balances(self) -> tuple[float, float]:
        """Return ``(usdc_balance, native_balance)`` for the trading wallet."""
        w3 = self._web3()

        def _read() -> tuple[float, float]:
            acct = w3.eth.account.from_key(
                self.settings.wallet_private_key.get_secret_value()
            )
            native_wei = w3.eth.get_balance(acct.address)
            usdc = w3.eth.contract(
                address=w3.to_checksum_address(self.settings.usdc_address),
                abi=_ERC20_ABI,
            )
            decimals = usdc.functions.decimals().call()
            raw = usdc.functions.balanceOf(acct.address).call()
            return raw / (10**decimals), native_wei / 1e18

        return await asyncio.to_thread(_read)

    # -- order I/O (overridable) -------------------------------------------
    async def _place_order(
        self, command: TradeCommand, limit_price: float, shares: float
    ) -> OrderAck:
        from py_clob_client.clob_types import OrderArgs
        from py_clob_client.order_builder.constants import BUY, SELL

        client = self._clob_client()
        args = OrderArgs(
            token_id=command.token_id,
            price=limit_price,
            size=shares,
            side=BUY if command.side == Side.BUY else SELL,
        )

        def _submit() -> dict:
            signed = client.create_order(args)
            return client.post_order(signed)

        resp = await asyncio.to_thread(_submit)
        return OrderAck(
            order_id=resp.get("orderID") or resp.get("orderId"),
            status=str(resp.get("status", "live")).lower(),
        )

    async def _poll_order(self, order_id: str) -> OrderState:
        client = self._clob_client()
        deadline = self.settings.order_poll_timeout_sec
        elapsed = 0.0
        last = OrderState(status="unknown")
        while elapsed < deadline:
            data = await asyncio.to_thread(client.get_order, order_id)
            status = str(data.get("status", "unknown")).lower()
            matched = _to_float(data.get("size_matched") or data.get("sizeMatched"))
            last = OrderState(
                status=status,
                fill_price=_to_float(data.get("price")),
                filled_size=matched,
            )
            if status in ("matched", "filled", "cancelled", "canceled"):
                break
            await asyncio.sleep(self.settings.order_poll_interval_sec)
            elapsed += self.settings.order_poll_interval_sec
        return last

    # -- orchestration ------------------------------------------------------
    async def execute(self, command: TradeCommand) -> ExecutionResult:
        """Run preflight checks, place a slippage-protected limit order, poll it."""
        s = self.settings
        if s.kill_switch:
            return await self._finish(command, _fail("kill switch engaged"), None, 0.0)

        # 1) gas price ceiling
        try:
            gas_gwei = await self.check_gas_price()
        except Exception as exc:  # noqa: BLE001
            return await self._finish(command, _fail(f"gas check failed: {exc}"), None, 0.0)
        if not is_gas_ok(gas_gwei, s.max_gas_price_gwei):
            return await self._finish(
                command, _fail(f"gas too high: {gas_gwei:.1f} gwei"), None, 0.0
            )

        # 2) balances
        try:
            usdc, native = await self.check_balances()
        except Exception as exc:  # noqa: BLE001
            return await self._finish(command, _fail(f"balance check failed: {exc}"), None, 0.0)
        ok, reason = check_balance_sufficient(
            usdc, native, command.size_usd, s.min_gas_balance
        )
        if not ok:
            return await self._finish(command, _fail(reason or "insufficient funds"), None, 0.0)

        # 3) price + size
        reference = command.limit_price or command.reference_price
        if reference is None or not 0.0 < reference < 1.0:
            return await self._finish(command, _fail("no valid reference price"), None, 0.0)
        limit_price = limit_price_with_slippage(
            command.side, reference, s.slippage_tolerance, s.price_tick_size
        )
        shares = shares_from_usd(command.size_usd, limit_price)
        if shares <= 0:
            return await self._finish(command, _fail("non-positive size"), limit_price, 0.0)

        # 4) place + poll
        try:
            ack = await self._place_order(command, limit_price, shares)
        except Exception as exc:  # noqa: BLE001
            return await self._finish(command, _fail(f"order placement failed: {exc}"), limit_price, shares)

        if ack.order_id is None:
            result = ExecutionResult(
                success=False, status="rejected", error="no order id returned"
            )
            return await self._finish(command, result, limit_price, shares)

        state = await self._poll_order(ack.order_id)
        status_enum = _STATUS_MAP.get(state.status, ExecutionStatus.OPEN)
        filled = status_enum in (ExecutionStatus.MATCHED, ExecutionStatus.FILLED)
        slippage = None
        if state.fill_price is not None and reference:
            slippage = (state.fill_price - reference) / reference
        result = ExecutionResult(
            success=filled,
            status=status_enum.value,
            order_id=ack.order_id,
            fill_price=state.fill_price,
            filled_size=state.filled_size,
            slippage=slippage,
        )
        return await self._finish(command, result, limit_price, shares, status_enum)

    async def _finish(
        self,
        command: TradeCommand,
        result: ExecutionResult,
        limit_price: float | None,
        shares: float,
        status_enum: ExecutionStatus | None = None,
    ) -> ExecutionResult:
        await self._persist_execution(command, result, limit_price, shares, status_enum)
        log.info(
            "execution token={} side={} status={} order={} err={}",
            command.token_id,
            command.side.value,
            result.status,
            result.order_id,
            result.error,
        )
        return result

    async def _persist_execution(
        self,
        command: TradeCommand,
        result: ExecutionResult,
        limit_price: float | None,
        shares: float,
        status_enum: ExecutionStatus | None,
    ) -> None:
        if status_enum is None:
            status_enum = (
                ExecutionStatus.FAILED if not result.success else ExecutionStatus.OPEN
            )
        execution = Execution(
            alert_id=command.alert_id,
            market_id=command.market_id or None,
            token_id=command.token_id or None,
            side=command.side,
            order_type=OrderType.LIMIT,
            mode=self.mode,
            status=status_enum,
            requested_price=limit_price,
            fill_price=result.fill_price,
            size=shares,
            notional_usd=command.size_usd,
            slippage=result.slippage,
            order_id=result.order_id,
            error=result.error,
        )
        async with session_scope() as session:
            session.add(execution)


def _to_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _fail(reason: str) -> ExecutionResult:
    return ExecutionResult(success=False, status="failed", error=reason)
