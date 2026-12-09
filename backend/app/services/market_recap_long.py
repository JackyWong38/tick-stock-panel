"""Independent schedule and archive for the long-form market recap."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from contextlib import suppress
from datetime import date, time
from pathlib import Path
from typing import Literal

from apscheduler.jobstores.base import JobLookupError
from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, Field, ValidationError, model_validator

from app import secrets_store
from app.market_time import cn_now
from app.services import market_recap_long_push, preferences, trading_day
from app.services.fs_utils import atomic_write_text

logger = logging.getLogger(__name__)
JOB_ID = "scheduled_market_recap_long"
_PREF_KEY = "long_market_review"
_FORMAT_VERSION = 4
_REPORT_TAIL = 60
_RETRY_DELAY_SECONDS = 300
_RETRY_WINDOW_SECONDS = 90 * 60


class Schedule(BaseModel):
    enabled: bool = False
    hour: int = Field(16, ge=15, le=23)
    minute: int = Field(10, ge=0, le=59)
    auto_push: bool = False
    channels: list[Literal["feishu", "wecom", "custom"]] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def validate_push(self):
        self.channels = list(dict.fromkeys(self.channels))
        if self.auto_push and not self.channels:
            raise ValueError("自动推送需要至少选择一个 Webhook 渠道")
        return self


def get_schedule() -> Schedule:
    try:
        return Schedule.model_validate(preferences.load().get(_PREF_KEY) or {})
    except ValidationError:
        return Schedule()


class LongReviewError(ValueError):
    """A report cannot be generated or sent with the available data/configuration."""


class MarketRecapLong:
    def __init__(self, repo, depth_service):
        self.repo = repo
        self.depth_service = depth_service
        self.root = Path(repo.store.data_dir) / "user_data" / "market_recap_long"
        self._report_lock = threading.Lock()
        self._push_lock = threading.Lock()
        self._task: asyncio.Task | None = None
        self.generation = {"status": "idle"}

    def configure_schedule(self, scheduler) -> None:
        if scheduler is None:
            return
        schedule = get_schedule()
        if schedule.enabled:
            scheduler.add_job(
                self.run_scheduled, trigger=CronTrigger(
                    day_of_week="mon-fri", hour=schedule.hour, minute=schedule.minute, timezone="Asia/Shanghai",
                ), id=JOB_ID, replace_existing=True, coalesce=True, misfire_grace_time=7200,
            )
        else:
            with suppress(JobLookupError):
                scheduler.remove_job(JOB_ID)

    def save_schedule(self, scheduler, schedule: Schedule) -> Schedule:
        preferences.save({_PREF_KEY: schedule.model_dump()})
        self.configure_schedule(scheduler)
        return schedule

    def image_path(self, day: date) -> Path:
        return self.root / f"{day.isoformat()}.png"

    def _content_path(self, day: date) -> Path:
        return self.root / f"{day.isoformat()}.content.json"

    def _read_content(self, day: date) -> dict | None:
        try:
            content = json.loads(self._content_path(day).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (ValueError, OSError):
            logger.warning("long recap content unreadable: %s", day)
            return None
        return content if isinstance(content, dict) and content.get("as_of") == day.isoformat() else None

    def _read_report(self, day: date) -> dict | None:
        with self._report_lock:
            try:
                return json.loads((self.root / f"{day.isoformat()}.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None

    def list_reports(self) -> list[dict]:
        reports = []
        for path in sorted(self.root.glob("????-??-??.json"), reverse=True)[:_REPORT_TAIL]:
            try:
                report = self._read_report(date.fromisoformat(path.stem))
            except (ValueError, OSError):
                logger.warning("long recap archive entry unreadable: %s", path.name)
                continue
            if isinstance(report, dict):
                reports.append(report)
        return reports

    def _write_report(self, day: date, report: dict) -> None:
        with self._report_lock:
            atomic_write_text(self.root / f"{day.isoformat()}.json", json.dumps(report, ensure_ascii=False))

    def _archive(self, day: date, report: dict, image: bytes) -> dict:
        from app.tickflow.repository import replace_with_retry

        with self._push_lock:
            previous = self._read_report(day)
            self.root.mkdir(parents=True, exist_ok=True)
            image_path = self.image_path(day)
            temporary = image_path.with_suffix(".tmp")
            temporary.write_bytes(image)
            replace_with_retry(temporary, image_path)
            atomic_write_text(self._content_path(day), json.dumps(report, ensure_ascii=False))
            current_version = previous is not None and previous.get("format_version") == _FORMAT_VERSION
            sections = report.get("sections") or []
            metadata = {
                "as_of": day.isoformat(),
                "created_at": cn_now().isoformat(),
                "format_version": _FORMAT_VERSION,
                "summary": report["summary"],
                "ai_status": report["ai_status"],
                "section_count": len(sections),
                "table_row_count": sum(len(section.get("rows") or []) for section in sections),
                "deliveries": previous.get("deliveries", {}) if current_version else {},
            }
            if previous:
                past_deliveries = dict(previous.get("past_deliveries", {}))
                if not current_version and previous.get("deliveries"):
                    past_deliveries[str(previous.get("format_version", "initial"))] = previous["deliveries"]
                if past_deliveries:
                    metadata["past_deliveries"] = past_deliveries
            self._write_report(day, metadata)
            return metadata

    def _select_day(self, target: date | None) -> date:
        now = cn_now()
        latest = self.repo.latest_daily_date()
        day = target or latest
        if day is None or latest is None or day > latest or day > now.date():
            raise LongReviewError("所选交易日的日线尚未就绪，请等待数据同步完成")
        if day == now.date() and now.time() < time(15):
            raise LongReviewError("当日尚未收盘，请在收盘后生成或选择历史交易日")
        return day

    async def start(self, target: date | None) -> dict:
        if self._task is not None and not self._task.done():
            return self.generation
        day = await asyncio.to_thread(self._select_day, target)
        if self._task is not None and not self._task.done():
            return self.generation
        self.generation = {"status": "running", "as_of": day.isoformat()}
        self._task = asyncio.create_task(self._generate(day), name=JOB_ID)
        return self.generation

    async def _generate(self, day: date) -> None:
        try:
            from app.services.market_recap_long_data import build_report
            from app.services.market_recap_long_image import render_report

            report = await asyncio.to_thread(self._read_report, day)
            if (
                report is None or report.get("format_version") != _FORMAT_VERSION
                or report["ai_status"] == "unavailable" or not self.image_path(day).is_file()
            ):
                content = await asyncio.to_thread(self._read_content, day)
                with secrets_store.ai_config_scope():
                    data = await build_report(self.repo, day, self.depth_service(), archived=content)
                if data.get("as_of") != day.isoformat():
                    raise LongReviewError("所选交易日的行情数据不完整")
                image = await asyncio.to_thread(render_report, data)
                await asyncio.to_thread(self._archive, day, data, image)
            self.generation = {"status": "succeeded", "as_of": day.isoformat()}
        except ValueError as exc:
            logger.warning("long recap %s could not be generated: %s", day, exc)
            self.generation = {"status": "failed", "as_of": day.isoformat(), "error": str(exc)}
        except Exception:
            logger.exception("long recap generation failed for %s", day)
            self.generation = {"status": "failed", "as_of": day.isoformat(), "error": "长图生成失败，请检查数据、字体与后端日志"}

    async def run_scheduled(self) -> None:
        now = cn_now()
        if trading_day.cached_verdict(now) is False:
            return
        today = now.date()
        day_text = today.isoformat()
        clock = asyncio.get_running_loop().time
        deadline = clock() + _RETRY_WINDOW_SECONDS
        while get_schedule().enabled and cn_now().date() == today:
            try:
                await self.start(today)
            except LongReviewError as exc:
                error = str(exc)
            else:
                # A manual run may already own the worker. Wait for it before retrying.
                await asyncio.shield(self._task)
                state = self.generation
                if state.get("as_of") == day_text and state["status"] == "succeeded":
                    schedule = get_schedule()
                    if schedule.enabled and schedule.auto_push and schedule.channels:
                        self.generation = {"status": "running", "as_of": day_text}
                        self._task = asyncio.create_task(asyncio.to_thread(self.push, today), name=JOB_ID)
                        try:
                            await asyncio.shield(self._task)
                        finally:
                            self.generation = state
                    return
                error = state.get("error") or "等待当前复盘任务完成"

            remaining = deadline - clock()
            if remaining <= 0:
                self.generation = {"status": "failed", "as_of": day_text, "error": error}
                return
            self.generation = {"status": "waiting", "as_of": day_text, "error": error}
            await asyncio.sleep(min(_RETRY_DELAY_SECONDS, remaining))
        if self.generation.get("as_of") == day_text and self.generation["status"] == "waiting":
            self.generation = {"status": "failed", "as_of": day_text, "error": "当日定时复盘已停止"}

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    def push(self, day: date) -> dict:
        with self._push_lock:
            report = self._read_report(day)
            if report is None or not self.image_path(day).is_file():
                raise FileNotFoundError("找不到这份长图复盘")
            channels = get_schedule().channels
            if not channels:
                raise LongReviewError("请先为长图复盘选择 Webhook 渠道")
            image = self.image_path(day).read_bytes()
            deliveries = report["deliveries"]
            for channel in channels:
                if deliveries.get(channel, {}).get("status") == "sent":
                    continue
                deliveries[channel] = market_recap_long_push.send_image(channel, report, image)
                self._write_report(day, report)
            return report
