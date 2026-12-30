from pydantic import BaseModel, Field
from datetime import datetime
from typing import Optional, Literal

class DepenseCreate(BaseModel):
    libelle: str
    montant: float = Field(gt=0, lt=1e14, multiple_of=0.01, allow_inf_nan=False)
    payment_id: int | None = Field(None, gt=0)
    envelope_id: int | None = Field(None, gt=0)
    envelope_name: str | None = Field(None, max_length=90)
    envelope_amount: float | None = Field(None, gt=0, lt=1e14, allow_inf_nan=False)
    categorie: Literal["Loyer", "Internet", "Transport", "Salaires", "Divers", "Electricité", "Logistique", "Fourniture"] = "Divers"

class DepenseOut(DepenseCreate):
    montant: float
    id: int
    date_depense: datetime

    class Config:
        from_attributes = True
