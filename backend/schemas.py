"""Правила учебной заявки и контракты локального API."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, StringConstraints, model_validator

PositiveNumber = Annotated[int, Field(gt=0, le=2**53 - 1)]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]


class Record(BaseModel):
    """Отклоняет лишние поля и неявное преобразование типов входных данных."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Payer(Record):
    """Хранит учебные реквизиты с ведущими нулями в кодах."""

    name: Text
    inn: str = Field(pattern=r"^[0-9]{10}$")
    kpp: str = Field(pattern=r"^[0-9]{9}$")
    address: Text
    email: EmailStr
    isFictional: Literal[True]
    note: Text


class PrivatePayer(Record):
    """Для новой заявки известна только почта покупателя, банковские данные не собираются."""

    name: Text
    email: EmailStr
    note: Text


class Invoice(Record):
    """Описывает документ без передачи серверного пути клиенту."""

    number: str = Field(pattern=r"^DEMO-[0-9]+$")
    filename: str = Field(pattern=r"^invoice-(demo|[0-9]+)\.pdf$")
    url: Text
    isTraining: Literal[True]
    note: Text


class Item(Record):
    """Связывает строку покупателя с предложением или ожиданием подбора."""

    id: PositiveNumber
    clientName: Text
    supplierName: Text | None
    supplierSku: Text | None
    quantity: PositiveNumber
    unit: Text
    unitPriceKopecks: PositiveNumber | None
    lineTotalKopecks: PositiveNumber | None
    shippingEta: Text | None
    status: Literal["matched", "pending"]

    @model_validator(mode="after")
    def check_offer(self) -> Self:
        """Проверяет отсутствие будущих значений и произведение цены на количество."""
        offer = (self.supplierName, self.supplierSku, self.unitPriceKopecks,
                 self.lineTotalKopecks, self.shippingEta)
        if self.status == "pending":
            if any(value is not None for value in offer):
                raise ValueError("Предложение ещё не готово")
        elif self.supplierName is None or self.unitPriceKopecks is None or (
            self.unitPriceKopecks * self.quantity != self.lineTotalKopecks
        ):
            raise ValueError("Товар или сумма позиции не согласованы")
        return self


class RequestedItem(Record):
    """Принимает от покупателя только название товара, количество и единицу."""

    clientName: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    quantity: int = Field(ge=1, le=1_000_000)
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]


class SelectedItem(Record):
    """Принимает ключ варианта без названия, цены и других подменяемых полей."""

    productId: str = Field(min_length=1, max_length=64)
    quantity: int = Field(ge=1, le=1_000_000)


class NewOrder(Record):
    """Ограничивает размер списка, который покупатель сохраняет в кабинете."""

    items: list[RequestedItem | SelectedItem] = Field(min_length=1, max_length=50)


class EstimateLine(Record):
    """Фиксирует характеристики и ориентировочную цену одной строки заявки."""

    features: str
    unitPriceKopecks: PositiveNumber | None
    lineTotalKopecks: PositiveNumber | None


class Estimate(Record):
    """Хранит расчёт по каталогу отдельно от предложений менеджера."""

    lines: dict[str, EstimateLine]
    totalKopecks: PositiveNumber | None
    unpricedCount: int = Field(ge=0)

    def check(self, items: list[Item]) -> None:
        """Сверяет снимок с исходными количествами, включая строки без цены."""
        if set(self.lines) != {str(item.id) for item in items}:
            raise ValueError("Позиции предварительного расчёта не совпадают с заявкой")
        amount = 0
        missing = 0
        for item in items:
            line = self.lines[str(item.id)]
            price = line.unitPriceKopecks
            expected = None if price is None else item.quantity * price
            if line.lineTotalKopecks != expected:
                raise ValueError("Ошибка в предварительной сумме строки")
            if expected is None:
                missing += 1
            else:
                amount += expected
        if self.totalKopecks != (amount or None) or self.unpricedCount != missing:
            raise ValueError("Ошибка в предварительном итоге")


class Order(Record):
    """Проверенная заявка в формате учебного JSON."""

    number: str = Field(pattern=r"^[0-9]{1,16}$")
    currency: Literal["RUB"]
    paymentStatus: Literal["unpaid"] | None
    processedCount: int = Field(ge=0)
    totalCount: PositiveNumber
    totalKopecks: int | None = Field(ge=0, le=2**53 - 1)
    payer: Payer | PrivatePayer | None
    invoice: Invoice | None
    items: list[Item]
    processingNote: Text
    created: str | None = None
    started: bool = False
    partialBefore: bool = False
    estimate: Estimate | None = None
    productIds: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_summary(self) -> Self:
        """Сверяет номер счёта, уникальность, счётчики и итог независимо от клиента."""
        if len(self.items) != self.totalCount or len({row.id for row in self.items}) != self.totalCount:
            raise ValueError("Проверьте число и номера позиций")
        if self.estimate is not None:
            self.estimate.check(self.items)
        totals = [row.lineTotalKopecks for row in self.items if row.lineTotalKopecks is not None]
        if self.processedCount != len(totals):
            raise ValueError("Число предложений расходится с позициями")
        if not totals:
            if any(value is not None for value in (self.totalKopecks, self.payer, self.invoice, self.paymentStatus)):
                raise ValueError("У сохранённого списка ещё нет предложения и счёта")
            return self
        if self.totalKopecks != sum(totals) or not self.payer or not self.invoice or not self.paymentStatus:
            raise ValueError("Предложение не согласовано со счётом")
        if self.invoice.number != f"DEMO-{self.number}":
            raise ValueError("Счёт относится к другой заявке")
        if self.number == "853933":
            if not isinstance(self.payer, Payer):
                raise ValueError("У исходной заявки должны быть полные реквизиты")
            filename, url = "invoice-demo.pdf", "/materials/invoice-demo.pdf"
        else:
            filename, url = f"invoice-{self.number}.pdf", f"/api/orders/{self.number}/invoice"
        if self.invoice.filename != filename or self.invoice.url != url:
            raise ValueError("Неверный файл счёта")
        return self


class Login(Record):
    """Входные данные для проверки пароля без изменения пробелов."""

    email: EmailStr
    password: SecretStr = Field(min_length=12, max_length=128)


class Registration(Login):
    """Запрос создания пользователя с повторным вводом пароля."""

    confirmation: SecretStr

    @model_validator(mode="after")
    def check_confirmation(self) -> Self:
        """Проверяет точное совпадение пароля и подтверждения."""
        if self.password != self.confirmation:
            raise ValueError("Пароли различаются")
        return self


class Profile(Record):
    """Доступное клиенту представление профиля."""

    email: EmailStr
    role: Literal["buyer", "manager"] = "buyer"


class OrderRef(Record):
    """Сводка для выбора заявки без реквизитов и списка товаров."""

    number: str
    processedCount: int
    totalCount: int
    totalKopecks: int | None


class ItemPreview(Record):
    """Показывает покупателю название и количество без данных поставщика."""

    clientName: Text
    quantity: PositiveNumber
    unit: Text


class OrderSummary(OrderRef):
    """Добавляет к сводке первые строки для узнавания заявки в списке."""

    estimatedTotalKopecks: PositiveNumber | None
    unpricedCount: int = Field(ge=0)
    paymentStatus: Literal["unpaid"] | None
    preview: list[ItemPreview] = Field(max_length=2)
    created: str | None
    started: bool
    invoiceNumber: str | None
    assigned: bool


class Version(Record):
    """Клиент подтверждает именно просмотренную версию документа."""

    expectedVersion: int = Field(ge=1, le=2**53 - 1)


class Offer(Record):
    """Предложение по строке покупателя, без права менять её количество."""

    lineId: PositiveNumber
    supplierName: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    supplierSku: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = None
    shippingEta: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    unitPriceKopecks: PositiveNumber


class Draft(Version):
    """Проверяет полный набор ещё не опубликованных строк."""

    offers: list[Offer] = Field(max_length=50)

    @model_validator(mode="after")
    def unique(self) -> Self:
        """Исключает двойной учёт строки в одном счёте."""
        if len({offer.lineId for offer in self.offers}) != len(self.offers):
            raise ValueError("Повторная позиция")
        return self


class WorkOrder(Record):
    """Представление для сотрудника без почты и реквизитов покупателя."""

    number: str
    version: int
    assigned: bool
    items: list[Item]
    productIds: dict[str, str]
    offers: list[Offer]
    invoiceNumber: str | None
