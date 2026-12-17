from datetime import UTC, date, datetime

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.services.macros import Macros


class MacroColumns:
    calories: Mapped[int] = mapped_column(Integer, default=0)
    protein: Mapped[float] = mapped_column(Float, default=0.0)
    fat: Mapped[float] = mapped_column(Float, default=0.0)
    carbs: Mapped[float] = mapped_column(Float, default=0.0)

    @property
    def macros(self) -> Macros:
        return Macros(self.calories, self.protein, self.fat, self.carbs)


class AppSettings(Base):
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    timezone: Mapped[str] = mapped_column(String(64))
    # Shows the log sheet's Scan a barcode row; the /barcode route works either way.
    barcode_scan: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())


class Target(MacroColumns, Base):
    __tablename__ = "targets"
    __table_args__ = (UniqueConstraint("effective_date", name="uq_targets_effective_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    effective_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class QuickFood(MacroColumns, Base):
    __tablename__ = "quick_foods"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    serving_label: Mapped[str] = mapped_column(String(50), default="")
    # GTIN-14 (zero-padded), so a UPC-A and the EAN-13 for the same product match. See services/barcodes.py.
    barcode: Mapped[str | None] = mapped_column(String(14), index=True, unique=True)


class HiddenRecentFood(MacroColumns, Base):
    """A Recent-list item the user removed; it reappears once logged again after hidden_at."""

    __tablename__ = "hidden_recent_foods"

    id: Mapped[int] = mapped_column(primary_key=True)
    name_key: Mapped[str] = mapped_column(String(100))
    hidden_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Entry(MacroColumns, Base):
    __tablename__ = "entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    logged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    name: Mapped[str | None] = mapped_column(String(100))
    servings: Mapped[float] = mapped_column(Float, default=1.0)
    quick_food_id: Mapped[int | None] = mapped_column(
        ForeignKey("quick_foods.id", ondelete="SET NULL")
    )


class WeighIn(Base):
    __tablename__ = "weigh_ins"
    __table_args__ = (UniqueConstraint("day", name="uq_weigh_ins_day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date)
    weight: Mapped[float] = mapped_column(Float)
    logged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Profile(Base):
    __tablename__ = "profile"

    id: Mapped[int] = mapped_column(primary_key=True)
    sex: Mapped[str | None] = mapped_column(String(10))
    birth_year: Mapped[int | None] = mapped_column(Integer)
    height_in: Mapped[float | None] = mapped_column(Float)
    goal: Mapped[str | None] = mapped_column(String(20))
    training: Mapped[str | None] = mapped_column(String(500))
    activity: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[str | None] = mapped_column(String(2000))
