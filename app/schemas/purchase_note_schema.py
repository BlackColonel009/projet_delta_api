from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class PurchaseNoteCreate(BaseModel):
    product_name: str = Field(min_length=1, max_length=180)
    supplier_id: int | None = Field(default=None, gt=0)
    supplier_name: str | None = Field(default=None, max_length=180)
    quantity: int = Field(gt=0, le=1000000)
    characteristics: str | None = None
    comment: str | None = None
    supplier_address: str | None = Field(default=None, max_length=500)
    ordered_at: datetime

    @field_validator("product_name", mode="before")
    @classmethod
    def clean_product_name(cls, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Le nom du produit est obligatoire")
        return value.strip()


class PurchaseNoteOut(BaseModel):
    id: int
    product_name: str
    supplier_id: int | None = None
    supplier_name: str | None = None
    quantity: int
    characteristics: str | None = None
    comment: str | None = None
    supplier_address: str | None = None
    stock_product_id: int | None = None
    stock_added_at: datetime | None = None
    ordered_at: datetime
    created_at: datetime

    class Config:
        from_attributes = True


class PurchaseNoteStockLink(BaseModel):
    product_id: int = Field(gt=0)
