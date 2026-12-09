from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List, Optional
from decimal import Decimal

from app.api.deps import get_db, get_current_tenant, get_current_user
from app.domain.inventory import Product, Warehouse, BinLocation, Batch, ExchangeRateHistory
from app.services.inventory_service import InventoryService
from app.services.currency_service import CurrencyService
from app.services.wms_service import WMSService
from app.schemas.inventory import (
    ProductCreate, ProductResponse,
    WarehouseCreate, WarehouseResponse,
    BinLocationCreate, BinLocationResponse,
    BatchCreate, BatchResponse,
    StockAdjustmentCreate, StockMovementResponse,
    StockChargeCreate, StockDischargeCreate,
    DispatchNoteCreate, DispatchNoteResponse,
    InitialStockImport
)
from app.api.deps import get_db, get_current_tenant, get_current_user, require_module, require_permissions
from app.domain.user import User
from pydantic import BaseModel

class RateUpdate(BaseModel):
    rate: float
    provider: str = "Manual"

class StockTransfer(BaseModel):
    product_id: int
    from_warehouse_id: int
    to_warehouse_id: int
    quantity: float

class RecalculatePricesRequest(BaseModel):
    margin_percent: float

router = APIRouter()

@router.get("/exchange-rate")
async def get_exchange_rate(
    sync_bcv: bool = False,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
):
    # Si no se fuerza sincronización BCV, respetar la tasa Manual configurada por el cliente
    if not sync_bcv:
        latest_res = await db.execute(
            select(ExchangeRateHistory)
            .where(ExchangeRateHistory.tenant_id == tenant_id)
            .order_by(ExchangeRateHistory.created_at.desc())
            .limit(1)
        )
        latest = latest_res.scalars().first()
        if latest and latest.rate and float(latest.rate) > 0:
            if (latest.provider or "").lower() == "manual":
                return {"rate": float(latest.rate), "provider": "Manual"}

    rate = CurrencyService.get_bcv_rate()
    new_hist = ExchangeRateHistory(rate=rate, provider="BCV", tenant_id=tenant_id)
    db.add(new_hist)
    await db.commit()
    return {"rate": rate, "provider": "BCV"}

@router.get("/exchange-rate/history")
async def get_exchange_history(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
):
    result = await db.execute(
        select(ExchangeRateHistory)
        .where(ExchangeRateHistory.tenant_id == tenant_id)
        .order_by(ExchangeRateHistory.created_at.desc())
        .limit(20)
    )
    return result.scalars().all()

@router.get("/alerts")
async def get_inventory_alerts(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
):
    return await WMSService.get_stock_alerts(db, tenant_id)

@router.post("/exchange-rate")
async def update_exchange_rate_manual(
    rate_in: RateUpdate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
):
    new_hist = ExchangeRateHistory(
        rate=rate_in.rate, 
        provider=rate_in.provider, 
        tenant_id=tenant_id
    )
    db.add(new_hist)
    await db.commit()
    return {"message": "Rate updated manually"}

@router.post("/transfers")
async def transfer_stock(
    transfer: StockTransfer,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    current_user: BaseModel = Depends(get_current_user),
    _: bool = Depends(require_module("inventory")),
    _perm: User = Depends(require_permissions(["inventory:transfer"])),
):
    await InventoryService.transfer_stock(
        db, transfer.product_id, transfer.from_warehouse_id,
        transfer.to_warehouse_id, transfer.quantity, tenant_id
    )
    return {"message": "Transferencia de mercancía completada con éxito"}

@router.post("/adjustments")
async def adjust_stock(
    adjustment: StockAdjustmentCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    current_user: BaseModel = Depends(get_current_user),
    _: bool = Depends(require_module("inventory")),
    _perm: User = Depends(require_permissions(["inventory:adjust"])),
):
    movement = await InventoryService.adjust_stock(
        db=db,
        adjustment=adjustment,
        tenant_id=tenant_id,
        user_id=current_user.id
    )
    return {"message": "Ajuste de inventario aplicado con éxito", "movement_id": movement.id}

@router.get("/adjustments", response_model=List[StockMovementResponse])
async def get_adjustments(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
    _perm: User = Depends(require_permissions(["inventory:read"])),
):
    from sqlalchemy.orm import selectinload
    from app.domain.inventory import StockMovement
    result = await db.execute(
        select(StockMovement)
        .where(StockMovement.tenant_id == tenant_id)
        .where(StockMovement.movement_type == "ADJUSTMENT")
        .options(selectinload(StockMovement.product))
        .options(selectinload(StockMovement.warehouse).selectinload(Warehouse.bins))
        .order_by(StockMovement.created_at.desc())
    )
    return result.scalars().all()

@router.post("/charges")
async def create_charge(
    charge: StockChargeCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    current_user: BaseModel = Depends(get_current_user),
    _: bool = Depends(require_module("inventory")),
    _perm: User = Depends(require_permissions(["inventory:charge"])),
):
    movement = await InventoryService.charge_stock(
        db=db,
        charge=charge,
        tenant_id=tenant_id,
        user_id=current_user.id
    )
    return {"message": "Cargo de mercancía registrado con éxito", "movement_id": movement.id}

@router.get("/charges", response_model=List[StockMovementResponse])
async def get_charges(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
):
    from sqlalchemy.orm import selectinload
    from app.domain.inventory import StockMovement, MovementSubtype
    result = await db.execute(
        select(StockMovement)
        .where(StockMovement.tenant_id == tenant_id)
        .where(StockMovement.movement_subtype == MovementSubtype.CHARGE)
        .options(selectinload(StockMovement.product))
        .options(selectinload(StockMovement.warehouse).selectinload(Warehouse.bins))
        .order_by(StockMovement.created_at.desc())
    )
    return result.scalars().all()

@router.post("/discharges")
async def create_discharge(
    discharge: StockDischargeCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    current_user: BaseModel = Depends(get_current_user),
    _: bool = Depends(require_module("inventory")),
    _perm: User = Depends(require_permissions(["inventory:discharge"])),
):
    movement = await InventoryService.discharge_stock(
        db=db,
        discharge=discharge,
        tenant_id=tenant_id,
        user_id=current_user.id
    )
    return {"message": "Descargo registrado con éxito", "movement_id": movement.id}

@router.get("/discharges", response_model=List[StockMovementResponse])
async def get_discharges(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
    _perm: User = Depends(require_permissions(["inventory:read"])),
):
    from sqlalchemy.orm import selectinload
    from app.domain.inventory import StockMovement, MovementType, MovementSubtype
    result = await db.execute(
        select(StockMovement)
        .where(StockMovement.tenant_id == tenant_id)
        .where(StockMovement.movement_type == MovementType.OUT)
        # Assuming most OUT movements that aren't SALES or TRANSFERS are DISCHARGES
        .where(StockMovement.movement_subtype != MovementSubtype.SALE)
        .where(StockMovement.movement_subtype != MovementSubtype.TRANSFER)
        .options(selectinload(StockMovement.product))
        .options(selectinload(StockMovement.warehouse).selectinload(Warehouse.bins))
        .order_by(StockMovement.created_at.desc())
    )
    return result.scalars().all()

# --- Products ---
async def _resolve_product_location(
    db: AsyncSession,
    tenant_id: int,
    warehouse_id: Optional[int],
    warehouse_name: Optional[str],
    bin_id: Optional[int],
    bin_code: Optional[str],
    aisle: Optional[str],
    shelf: Optional[str],
    other: Optional[str],
):
    """Resuelve o crea Almacén y BinLocation (Pasillo / Estante / Otro) para un producto o carga masiva."""
    from sqlalchemy import func as sa_func
    resolved_wh_id = warehouse_id
    if not resolved_wh_id and warehouse_name and warehouse_name.strip():
        w_name = warehouse_name.strip()
        wh_res = await db.execute(
            select(Warehouse).where(
                Warehouse.tenant_id == tenant_id,
                sa_func.lower(Warehouse.name) == w_name.lower(),
            )
        )
        wh = wh_res.scalars().first()
        if not wh:
            wh = Warehouse(name=w_name, tenant_id=tenant_id, is_active=True)
            db.add(wh)
            await db.flush()
        resolved_wh_id = wh.id

    c_aisle = (aisle or "").strip() or None
    c_shelf = (shelf or "").strip() or None
    c_other = (other or "").strip() or None
    c_code = (bin_code or "").strip() or None

    resolved_bin_id = bin_id
    if resolved_bin_id:
        b_res = await db.execute(
            select(BinLocation).where(BinLocation.id == resolved_bin_id, BinLocation.tenant_id == tenant_id)
        )
        b_obj = b_res.scalars().first()
        if b_obj:
            if not c_aisle:
                c_aisle = b_obj.aisle
            if not c_shelf:
                c_shelf = b_obj.shelf
            if not c_other:
                c_other = b_obj.level_or_other
    elif resolved_wh_id and (c_code or c_aisle or c_shelf or c_other):
        parts = [
            f"Pasillo {c_aisle}" if c_aisle else "",
            f"Estante {c_shelf}" if c_shelf else "",
            c_other or "",
        ]
        built_code = c_code or " / ".join([p for p in parts if p])
        b_res = await db.execute(
            select(BinLocation).where(
                BinLocation.tenant_id == tenant_id,
                BinLocation.warehouse_id == resolved_wh_id,
                sa_func.lower(BinLocation.code) == built_code.lower(),
            )
        )
        b_obj = b_res.scalars().first()
        if not b_obj:
            b_obj = BinLocation(
                warehouse_id=resolved_wh_id,
                code=built_code,
                aisle=c_aisle,
                shelf=c_shelf,
                level_or_other=c_other,
                tenant_id=tenant_id,
            )
            db.add(b_obj)
            await db.flush()
        resolved_bin_id = b_obj.id

    return resolved_wh_id, resolved_bin_id, c_aisle, c_shelf, c_other


@router.get("/products", response_model=List[ProductResponse])
async def get_products(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
    _perm: User = Depends(require_permissions(["inventory:read"])),
):
    result = await db.execute(select(Product).where(Product.tenant_id == tenant_id))
    products = result.scalars().all()
    
    from app.domain.inventory import StockSummary
    from sqlalchemy import func
    
    stock_stmt = (
        select(StockSummary.product_id, func.sum(StockSummary.quantity))
        .where(StockSummary.tenant_id == tenant_id)
        .group_by(StockSummary.product_id)
    )
    stock_result = await db.execute(stock_stmt)
    stock_dict = {row[0]: row[1] for row in stock_result.all()}

    wh_res = await db.execute(select(Warehouse.id, Warehouse.name).where(Warehouse.tenant_id == tenant_id))
    wh_names = {r[0]: r[1] for r in wh_res.all()}
    bin_res = await db.execute(select(BinLocation.id, BinLocation.code).where(BinLocation.tenant_id == tenant_id))
    bin_codes = {r[0]: r[1] for r in bin_res.all()}
    
    rate_val = CurrencyService.get_bcv_rate()
    rate = Decimal(str(rate_val)) if rate_val and rate_val > 0 else Decimal('1.0')
    for product in products:
        product.stock = Decimal(str(stock_dict.get(product.id, 0.0)))
        product.default_warehouse_name = wh_names.get(product.default_warehouse_id) if product.default_warehouse_id else None
        product.default_bin_code = bin_codes.get(product.default_bin_id) if product.default_bin_id else None
        # Stored in Bs, convert to USD for frontend UI
        if product.price is not None:
            product.price = round(Decimal(str(product.price)) / rate, 4)
        if getattr(product, 'price_2', None) is not None:
            product.price_2 = round(Decimal(str(product.price_2)) / rate, 4)
        else:
            product.price_2 = Decimal('0.0000')
        if getattr(product, 'price_3', None) is not None:
            product.price_3 = round(Decimal(str(product.price_3)) / rate, 4)
        else:
            product.price_3 = Decimal('0.0000')
        if product.cost is not None:
            product.cost = round(Decimal(str(product.cost)) / rate, 4)
        if product.average_cost is not None:
            product.average_cost = round(Decimal(str(product.average_cost)) / rate, 4)
        
    return products

@router.post("/products", response_model=ProductResponse)
async def create_product(
    product_in: ProductCreate, 
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory")),
    _perm: User = Depends(require_permissions(["inventory:write"])),
):
    from sqlalchemy.exc import IntegrityError
    rate_val = CurrencyService.get_bcv_rate()
    rate = Decimal(str(rate_val)) if rate_val and rate_val > 0 else Decimal('1.0')
    
    # Convert input USD to Bs using daily exchange rate before storing
    product_data = product_in.model_dump()
    wh_name = product_data.pop("warehouse_name", None)
    b_code = product_data.pop("bin_code", None)
    r_wh, r_bin, r_aisle, r_shelf, r_other = await _resolve_product_location(
        db, tenant_id,
        product_data.get("default_warehouse_id"), wh_name,
        product_data.get("default_bin_id"), b_code,
        product_data.get("location_aisle"), product_data.get("location_shelf"), product_data.get("location_other"),
    )
    product_data["default_warehouse_id"] = r_wh
    product_data["default_bin_id"] = r_bin
    product_data["location_aisle"] = r_aisle
    product_data["location_shelf"] = r_shelf
    product_data["location_other"] = r_other

    if product_data.get("price") is not None:
        product_data["price"] = Decimal(str(product_data["price"])) * rate
    if product_data.get("price_2") is not None:
        product_data["price_2"] = Decimal(str(product_data["price_2"])) * rate
    if product_data.get("price_3") is not None:
        product_data["price_3"] = Decimal(str(product_data["price_3"])) * rate
    if product_data.get("cost") is not None:
        product_data["cost"] = Decimal(str(product_data["cost"])) * rate
    if product_data.get("average_cost") is not None:
        product_data["average_cost"] = Decimal(str(product_data["average_cost"])) * rate
    
    new_product = Product(**product_data, tenant_id=tenant_id)
    db.add(new_product)
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        error_msg = str(e.orig)
        if "sku" in error_msg.lower():
            raise HTTPException(status_code=400, detail="El SKU ingresado ya está registrado para otro producto. Por favor, utiliza un SKU único.")
        raise HTTPException(status_code=400, detail="Error de integridad: verifica que los datos sean válidos.")
    await db.refresh(new_product)
    new_product.stock = Decimal('0.0')
    
    # Present USD to the frontend
    if new_product.price is not None:
        new_product.price = round(Decimal(str(new_product.price)) / rate, 4)
    if getattr(new_product, 'price_2', None) is not None:
        new_product.price_2 = round(Decimal(str(new_product.price_2)) / rate, 4)
    if getattr(new_product, 'price_3', None) is not None:
        new_product.price_3 = round(Decimal(str(new_product.price_3)) / rate, 4)
    if new_product.cost is not None:
        new_product.cost = round(Decimal(str(new_product.cost)) / rate, 4)
    if new_product.average_cost is not None:
        new_product.average_cost = round(Decimal(str(new_product.average_cost)) / rate, 4)
    
    return new_product

@router.put("/products/{product_id}", response_model=ProductResponse)
async def update_product(
    product_id: int,
    product_in: ProductCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    from sqlalchemy.exc import IntegrityError
    result = await db.execute(
        select(Product)
        .where(Product.id == product_id)
        .where(Product.tenant_id == tenant_id)
    )
    product = result.scalars().first()
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
        
    rate_val = CurrencyService.get_bcv_rate()
    rate = Decimal(str(rate_val)) if rate_val and rate_val > 0 else Decimal('1.0')
    product_data = product_in.model_dump()
    wh_name = product_data.pop("warehouse_name", None)
    b_code = product_data.pop("bin_code", None)
    r_wh, r_bin, r_aisle, r_shelf, r_other = await _resolve_product_location(
        db, tenant_id,
        product_data.get("default_warehouse_id"), wh_name,
        product_data.get("default_bin_id"), b_code,
        product_data.get("location_aisle"), product_data.get("location_shelf"), product_data.get("location_other"),
    )
    product_data["default_warehouse_id"] = r_wh
    product_data["default_bin_id"] = r_bin
    product_data["location_aisle"] = r_aisle
    product_data["location_shelf"] = r_shelf
    product_data["location_other"] = r_other

    if product_data.get("price") is not None:
        product_data["price"] = Decimal(str(product_data["price"])) * rate
    if product_data.get("price_2") is not None:
        product_data["price_2"] = Decimal(str(product_data["price_2"])) * rate
    if product_data.get("price_3") is not None:
        product_data["price_3"] = Decimal(str(product_data["price_3"])) * rate
    if product_data.get("cost") is not None:
        product_data["cost"] = Decimal(str(product_data["cost"])) * rate
    if product_data.get("average_cost") is not None:
        product_data["average_cost"] = Decimal(str(product_data["average_cost"])) * rate
    
    for field, value in product_data.items():
        setattr(product, field, value)
        
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        error_msg = str(e.orig)
        if "sku" in error_msg.lower():
            raise HTTPException(status_code=400, detail="El SKU ingresado ya está registrado para otro producto. Por favor, utiliza un SKU único.")
        raise HTTPException(status_code=400, detail="Error de integridad: verifica que los datos sean válidos.")
        
    await db.refresh(product)
    
    from app.domain.inventory import StockSummary
    from sqlalchemy import func
    stock_result = await db.execute(
        select(func.sum(StockSummary.quantity))
        .where(StockSummary.product_id == product.id)
        .where(StockSummary.tenant_id == tenant_id)
    )
    product.stock = Decimal(str(stock_result.scalar() or 0.0))
    
    # Present USD to the frontend
    if product.price is not None:
        product.price = round(Decimal(str(product.price)) / rate, 4)
    if getattr(product, 'price_2', None) is not None:
        product.price_2 = round(Decimal(str(product.price_2)) / rate, 4)
    if getattr(product, 'price_3', None) is not None:
        product.price_3 = round(Decimal(str(product.price_3)) / rate, 4)
    if product.cost is not None:
        product.cost = round(Decimal(str(product.cost)) / rate, 4)
    if product.average_cost is not None:
        product.average_cost = round(Decimal(str(product.average_cost)) / rate, 4)
    
    return product

@router.delete("/products/{product_id}")
async def delete_product(
    product_id: int,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    result = await db.execute(
        select(Product)
        .where(Product.id == product_id)
        .where(Product.tenant_id == tenant_id)
    )
    product = result.scalars().first()
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
        
    await db.delete(product)
    await db.commit()
    return {"message": "Producto eliminado"}


@router.post("/products/import")
async def import_products_bulk(
    products_in: List[ProductCreate],
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory"))
):
    imported_count = 0
    errors = []
    rate_val = CurrencyService.get_bcv_rate()
    rate = Decimal(str(rate_val)) if rate_val and rate_val > 0 else Decimal('1.0')
    
    for idx, p_in in enumerate(products_in):
        if not p_in.sku or not p_in.name:
            errors.append(f"Fila {idx+1}: SKU y Nombre son campos obligatorios.")
            continue
            
        # Check if already exists
        check_stmt = select(Product).where(Product.sku == p_in.sku, Product.tenant_id == tenant_id)
        res = await db.execute(check_stmt)
        existing = res.scalars().first()
        
        price_bs = Decimal(str(p_in.price)) * rate if p_in.price is not None else Decimal('0.0')
        price_2_bs = Decimal(str(p_in.price_2)) * rate if getattr(p_in, 'price_2', None) is not None else Decimal('0.0')
        price_3_bs = Decimal(str(p_in.price_3)) * rate if getattr(p_in, 'price_3', None) is not None else Decimal('0.0')
        cost_bs = Decimal(str(p_in.cost)) * rate if p_in.cost is not None else Decimal('0.0')
        avg_cost_bs = Decimal(str(p_in.average_cost)) * rate if p_in.average_cost is not None else Decimal('0.0')
        
        product_data = p_in.model_dump()
        wh_name = product_data.pop("warehouse_name", None)
        b_code = product_data.pop("bin_code", None)
        r_wh, r_bin, r_aisle, r_shelf, r_other = await _resolve_product_location(
            db, tenant_id,
            product_data.get("default_warehouse_id"), wh_name,
            product_data.get("default_bin_id"), b_code,
            product_data.get("location_aisle"), product_data.get("location_shelf"), product_data.get("location_other"),
        )
        product_data["default_warehouse_id"] = r_wh
        product_data["default_bin_id"] = r_bin
        product_data["location_aisle"] = r_aisle
        product_data["location_shelf"] = r_shelf
        product_data["location_other"] = r_other

        if existing:
            # Update existing
            for field, value in product_data.items():
                if field == "price":
                    existing.price = price_bs
                elif field == "price_2":
                    existing.price_2 = price_2_bs
                elif field == "price_3":
                    existing.price_3 = price_3_bs
                elif field == "cost":
                    existing.cost = cost_bs
                elif field == "average_cost":
                    existing.average_cost = avg_cost_bs
                else:
                    setattr(existing, field, value)
        else:
            # Create new
            product_data["price"] = price_bs
            product_data["price_2"] = price_2_bs
            product_data["price_3"] = price_3_bs
            product_data["cost"] = cost_bs
            product_data["average_cost"] = avg_cost_bs
            new_p = Product(**product_data, tenant_id=tenant_id)
            db.add(new_p)
            
        imported_count += 1
        
    await db.commit()
    return {"status": "success", "imported": imported_count, "errors": errors}

@router.post("/import-initial-stock")
async def import_initial_stock(
    items_in: List[InitialStockImport],
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    current_user: BaseModel = Depends(get_current_user),
    _: bool = Depends(require_module("inventory"))
):
    from sqlalchemy.exc import IntegrityError
    from app.domain.inventory import MovementType, MovementSubtype
    
    imported_count = 0
    errors = []
    
    for idx, item in enumerate(items_in):
        if not item.sku:
            errors.append(f"Fila {idx+1}: El SKU es obligatorio.")
            continue
            
        # 1. Require existing Product in Catalog (Standard ERP flow)
        check_stmt = select(Product).where(Product.sku == item.sku.strip(), Product.tenant_id == tenant_id)
        res = await db.execute(check_stmt)
        product = res.scalars().first()
        
        if not product:
            errors.append(f"Fila {idx+1}: El SKU '{item.sku}' no existe en el Catálogo de Productos. Créalo primero en Catálogo.")
            continue
            
        # 2. Inject Initial Stock into Warehouse (with optional detailed location)
        if item.quantity > 0:
            r_wh, r_bin, r_aisle, r_shelf, r_other = await _resolve_product_location(
                db, tenant_id,
                item.warehouse_id, None,
                item.bin_location_id, item.bin_code,
                item.aisle, item.shelf, item.other_location,
            )
            if r_wh and not product.default_warehouse_id:
                product.default_warehouse_id = r_wh
            if r_bin and not product.default_bin_id:
                product.default_bin_id = r_bin
            if r_aisle and not product.location_aisle:
                product.location_aisle = r_aisle
            if r_shelf and not product.location_shelf:
                product.location_shelf = r_shelf
            if r_other and not product.location_other:
                product.location_other = r_other

            charge = StockChargeCreate(
                product_id=product.id,
                warehouse_id=r_wh or item.warehouse_id,
                bin_location_id=r_bin,
                quantity=item.quantity,
                reference=item.reference or f"Cargo Inicial - Fila {idx+1}",
                notes=item.notes or "Importación masiva de saldo inicial"
            )
            await InventoryService.charge_stock(
                db=db,
                charge=charge,
                tenant_id=tenant_id,
                user_id=current_user.id
            )
            imported_count += 1
        
    await db.commit()
    return {"status": "success", "imported": imported_count, "errors": errors}

@router.post("/products/recalculate")
async def recalculate_product_prices(
    req: RecalculatePricesRequest,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory"))
):
    # Fetch all products
    result = await db.execute(select(Product).where(Product.tenant_id == tenant_id))
    products = result.scalars().all()
    
    updated_count = 0
    for product in products:
        if product.cost is not None and product.cost > 0:
            product.price = product.cost * (1 + req.margin_percent / 100)
            updated_count += 1
            
    await db.commit()
    return {"status": "success", "updated_count": updated_count}


# --- Warehouses ---
@router.get("/warehouses", response_model=List[WarehouseResponse])
async def get_warehouses(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    from sqlalchemy.orm import selectinload
    result = await db.execute(
        select(Warehouse)
        .where(Warehouse.tenant_id == tenant_id)
        .options(selectinload(Warehouse.bins))
    )
    return result.scalars().all()

@router.post("/warehouses", response_model=WarehouseResponse)
async def create_warehouse(
    warehouse_in: WarehouseCreate, 
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    from app.domain.inventory import StockSummary

    new_warehouse = Warehouse(
        name=warehouse_in.name,
        address=warehouse_in.address,
        is_active=warehouse_in.is_active,
        tenant_id=tenant_id,
    )
    db.add(new_warehouse)
    await db.flush()

    # Si al crear el almacén se especificaron límites de stock mínimo por producto o un mínimo por defecto:
    prod_res = await db.execute(select(Product).where(Product.tenant_id == tenant_id))
    all_products = prod_res.scalars().all()

    custom_limits_map = {}
    if warehouse_in.product_min_stocks:
        for item in warehouse_in.product_min_stocks:
            custom_limits_map[item.product_id] = item

    default_min = Decimal(str(warehouse_in.default_min_stock)) if warehouse_in.default_min_stock is not None else None

    if custom_limits_map or (default_min is not None and default_min > 0):
        for prod in all_products:
            cfg = custom_limits_map.get(prod.id)
            min_val = Decimal(str(cfg.min_stock)) if cfg else (default_min if default_min is not None else Decimal(str(prod.min_stock or 0)))
            init_qty = Decimal(str(cfg.initial_quantity)) if (cfg and cfg.initial_quantity is not None) else Decimal('0.0000')

            if min_val > 0 or init_qty > 0:
                if prod.min_stock is None or Decimal(str(prod.min_stock)) == 0:
                    prod.min_stock = min_val
                summary = StockSummary(
                    product_id=prod.id,
                    warehouse_id=new_warehouse.id,
                    quantity=init_qty,
                    min_stock=min_val,
                    tenant_id=tenant_id,
                )
                db.add(summary)

    await db.commit()
    await db.refresh(new_warehouse, attribute_names=['bins'])
    return new_warehouse


@router.get("/warehouses/{warehouse_id}/stock-limits")
async def get_warehouse_stock_limits(
    warehouse_id: int,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
):
    """
    Devuelve todos los productos del catálogo junto con su existencia actual y su Stock Mínimo
    de reposición configurado específicamente en este almacén.
    """
    from app.domain.inventory import StockSummary

    prod_res = await db.execute(select(Product).where(Product.tenant_id == tenant_id).order_by(Product.name.asc()))
    products = prod_res.scalars().all()

    sum_res = await db.execute(
        select(StockSummary).where(
            StockSummary.warehouse_id == warehouse_id,
            StockSummary.tenant_id == tenant_id,
        )
    )
    summaries = sum_res.scalars().all()
    by_prod: dict[int, dict] = {}
    for s in summaries:
        if s.product_id not in by_prod:
            by_prod[s.product_id] = {"quantity": 0.0, "min_stock": 0.0}
        by_prod[s.product_id]["quantity"] += float(s.quantity or 0.0)
        if float(getattr(s, "min_stock", 0.0) or 0.0) > by_prod[s.product_id]["min_stock"]:
            by_prod[s.product_id]["min_stock"] = float(s.min_stock or 0.0)

    result_list = []
    for p in products:
        info = by_prod.get(p.id, {"quantity": 0.0, "min_stock": float(p.min_stock or 0.0)})
        eff_min = info["min_stock"] if info["min_stock"] > 0 else float(p.min_stock or 0.0)
        qty = info["quantity"]
        result_list.append({
            "product_id": p.id,
            "sku": p.sku,
            "name": p.name,
            "unit_of_measure": p.unit_of_measure or "unid",
            "current_stock": round(qty, 2),
            "min_stock": round(eff_min, 2),
            "needs_restock": eff_min > 0 and qty <= eff_min,
        })
    return result_list


@router.post("/warehouses/{warehouse_id}/stock-limits")
async def update_warehouse_stock_limits(
    warehouse_id: int,
    items: List[dict],
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
):
    """
    Actualiza el Stock Mínimo (alarma de reposición) por producto para un almacén específico.
    """
    from app.domain.inventory import StockSummary

    for item in items:
        pid = int(item.get("product_id", 0))
        if not pid:
            continue
        min_val = Decimal(str(item.get("min_stock", 0) or 0))

        stmt = select(StockSummary).where(
            StockSummary.product_id == pid,
            StockSummary.warehouse_id == warehouse_id,
            StockSummary.tenant_id == tenant_id,
        )
        res = await db.execute(stmt)
        summary = res.scalars().first()
        if summary:
            summary.min_stock = min_val
        else:
            summary = StockSummary(
                product_id=pid,
                warehouse_id=warehouse_id,
                quantity=Decimal('0.0000'),
                min_stock=min_val,
                tenant_id=tenant_id,
            )
            db.add(summary)

        # También sincronizar el min_stock base del producto si estaba en 0
        prod_res = await db.execute(select(Product).where(Product.id == pid, Product.tenant_id == tenant_id))
        prod = prod_res.scalars().first()
        if prod and (prod.min_stock is None or float(prod.min_stock) == 0):
            prod.min_stock = min_val

    await db.commit()
    return {"status": "success", "message": "Límites de stock mínimo y alarmas de reposición actualizados en el almacén."}

# --- Bin Locations ---
@router.get("/warehouses/{warehouse_id}/bins", response_model=List[BinLocationResponse])
async def get_bins(
    warehouse_id: int,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    result = await db.execute(
        select(BinLocation)
        .where(BinLocation.warehouse_id == warehouse_id)
        .where(BinLocation.tenant_id == tenant_id)
    )
    return result.scalars().all()

@router.post("/bins", response_model=BinLocationResponse)
async def create_bin(
    bin_in: BinLocationCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    data = bin_in.model_dump()
    if not (data.get("code") or "").strip():
        parts = [
            f"Pasillo {data['aisle'].strip()}" if (data.get("aisle") or "").strip() else "",
            f"Estante {data['shelf'].strip()}" if (data.get("shelf") or "").strip() else "",
            (data.get("level_or_other") or "").strip(),
        ]
        data["code"] = " / ".join([p for p in parts if p]) or "UBIC-GENERAL"
    new_bin = BinLocation(**data, tenant_id=tenant_id)
    db.add(new_bin)
    await db.commit()
    await db.refresh(new_bin)
    return new_bin

# --- Batches ---
@router.get("/products/{product_id}/batches", response_model=List[BatchResponse])
async def get_product_batches(
    product_id: int,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    result = await db.execute(
        select(Batch)
        .where(Batch.product_id == product_id)
        .where(Batch.tenant_id == tenant_id)
    )
    return result.scalars().all()

@router.post("/batches", response_model=BatchResponse)
async def create_batch(
    batch_in: BatchCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    new_batch = Batch(**batch_in.model_dump(), tenant_id=tenant_id)
    db.add(new_batch)
    await db.commit()
    await db.refresh(new_batch)
    return new_batch
@router.post("/dispatch-notes/{dispatch_note_id}/dispatch")
async def confirm_dispatch(
    dispatch_note_id: int,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    current_user: BaseModel = Depends(get_current_user),
    _: bool = Depends(require_module("inventory")),
):
    """Confirma el despacho de una nota: mueve stock del almacén origen al destino."""
    from app.domain.inventory import DispatchNote, DispatchNoteItem, MovementType, MovementSubtype
    from sqlalchemy.orm import selectinload

    result = await db.execute(
        select(DispatchNote)
        .where(DispatchNote.id == dispatch_note_id, DispatchNote.tenant_id == tenant_id)
        .options(selectinload(DispatchNote.items))
    )
    note = result.scalars().first()
    if not note:
        raise HTTPException(status_code=404, detail="Nota de despacho no encontrada")
    if note.status not in ["PENDING", "IN_TRANSIT"]:
        raise HTTPException(status_code=400, detail=f"La nota ya fue procesada (status: {note.status})")

    for item in note.items:
        # Descarga del almacén origen
        await WMSService.register_movement(
            db=db,
            product_id=item.product_id,
            warehouse_id=note.source_warehouse_id,
            movement_type=MovementType.OUT,
            movement_subtype=MovementSubtype.DISCHARGE,
            quantity=item.quantity,
            reference=f"Despacho #{dispatch_note_id}",
            tenant_id=tenant_id,
            user_id=current_user.id,
            user_name=current_user.username,
        )
        # Carga en almacén destino
        await WMSService.register_movement(
            db=db,
            product_id=item.product_id,
            warehouse_id=note.destination_warehouse_id,
            movement_type=MovementType.IN,
            movement_subtype=MovementSubtype.CHARGE,
            quantity=item.quantity,
            reference=f"Recepción Despacho #{dispatch_note_id}",
            tenant_id=tenant_id,
            user_id=current_user.id,
            user_name=current_user.username,
        )

    note.status = "RECEIVED"
    await db.commit()
    return {"message": f"Despacho #{dispatch_note_id} confirmado. Stock transferido correctamente."}

@router.get("/dispatch-notes", response_model=List[DispatchNoteResponse])
async def list_dispatch_notes(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant)
):
    from app.domain.inventory import DispatchNote, DispatchNoteItem
    from app.schemas.inventory import DispatchNoteResponse
    from sqlalchemy.orm import selectinload
    
    result = await db.execute(
        select(DispatchNote)
        .where(DispatchNote.tenant_id == tenant_id)
        .options(
            selectinload(DispatchNote.items).selectinload(DispatchNoteItem.product),
            selectinload(DispatchNote.source_warehouse),
            selectinload(DispatchNote.destination_warehouse)
        )
    )
    return result.scalars().all()

@router.post("/dispatch-notes", response_model=DispatchNoteResponse)
async def create_dispatch_note(
    note_in: DispatchNoteCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    current_user: BaseModel = Depends(get_current_user)
):
    from app.domain.inventory import DispatchNote, DispatchNoteItem
    from app.schemas.inventory import DispatchNoteResponse
    from sqlalchemy.orm import selectinload
    
    # 1. Create the master DispatchNote record
    new_note = DispatchNote(
        source_warehouse_id=note_in.source_warehouse_id,
        destination_warehouse_id=note_in.destination_warehouse_id,
        reference=note_in.reference,
        status="PENDING",
        tenant_id=tenant_id
    )
    db.add(new_note)
    await db.flush() # gets new_note.id
    
    # 2. Add the items
    for item in note_in.items:
        new_item = DispatchNoteItem(
            dispatch_note_id=new_note.id,
            product_id=item.product_id,
            quantity=item.quantity,
            tenant_id=tenant_id
        )
        db.add(new_item)
        
    await db.commit()
    
    # Fetch complete note to return
    result = await db.execute(
        select(DispatchNote)
        .where(DispatchNote.id == new_note.id)
        .options(
            selectinload(DispatchNote.items).selectinload(DispatchNoteItem.product),
            selectinload(DispatchNote.source_warehouse),
            selectinload(DispatchNote.destination_warehouse)
        )
    )
    return result.scalars().first()

# --- Inventory Audits ---
from app.domain.inventory import InventoryAudit, InventoryAuditDetail
from app.schemas.inventory import InventoryAuditCreate, InventoryAuditResponse, InventoryAuditDetailCreate, InventoryAuditDetailResponse

@router.get("/audits", response_model=List[InventoryAuditResponse])
async def get_audits(
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory"))
):
    result = await db.execute(
        select(InventoryAudit)
        .where(InventoryAudit.tenant_id == tenant_id)
        .options(
            selectinload(InventoryAudit.warehouse),
            selectinload(InventoryAudit.details).selectinload(InventoryAuditDetail.product)
        )
        .order_by(InventoryAudit.created_at.desc())
    )
    return result.scalars().all()

@router.post("/audits", response_model=InventoryAuditResponse)
async def create_audit(
    audit_in: InventoryAuditCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory"))
):
    # Crear auditoría
    audit = InventoryAudit(
        warehouse_id=audit_in.warehouse_id,
        name=audit_in.name,
        notes=audit_in.notes,
        tenant_id=tenant_id,
        status="IN_PROGRESS"
    )
    db.add(audit)
    await db.flush()
    
    # Pre-cargar todos los productos como detalles esperando ser contados
    result = await db.execute(select(Product).where(Product.tenant_id == tenant_id))
    products = result.scalars().all()
    
    for p in products:
        db.add(InventoryAuditDetail(
            audit_id=audit.id,
            product_id=p.id,
            expected_quantity=p.stock,
            tenant_id=tenant_id
        ))
        
    await db.commit()
    
    # Devolver con relaciones
    res = await db.execute(
        select(InventoryAudit).where(InventoryAudit.id == audit.id)
        .options(selectinload(InventoryAudit.warehouse), selectinload(InventoryAudit.details).selectinload(InventoryAuditDetail.product))
    )
    return res.scalars().first()

@router.post("/audits/{audit_id}/details")
async def add_audit_detail(
    audit_id: int,
    detail_in: InventoryAuditDetailCreate,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    _: bool = Depends(require_module("inventory"))
):
    # Buscar el detalle existente
    result = await db.execute(
        select(InventoryAuditDetail)
        .where(InventoryAuditDetail.audit_id == audit_id, InventoryAuditDetail.product_id == detail_in.product_id, InventoryAuditDetail.tenant_id == tenant_id)
    )
    detail = result.scalars().first()
    
    if not detail:
        raise HTTPException(status_code=404, detail="Producto no encontrado en esta auditoría")
        
    detail.counted_quantity = detail_in.counted_quantity
    detail.difference = detail_in.counted_quantity - detail.expected_quantity
    await db.commit()
    return {"message": "Conteo registrado"}

@router.post("/audits/{audit_id}/apply")
async def apply_audit(
    audit_id: int,
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_current_tenant),
    current_user: BaseModel = Depends(get_current_user),
    _: bool = Depends(require_module("inventory"))
):
    result = await db.execute(
        select(InventoryAudit).where(InventoryAudit.id == audit_id, InventoryAudit.tenant_id == tenant_id)
        .options(selectinload(InventoryAudit.details))
    )
    audit = result.scalars().first()
    if not audit:
        raise HTTPException(status_code=404, detail="Auditoría no encontrada")
    if audit.status == "COMPLETED":
        raise HTTPException(status_code=400, detail="Auditoría ya aplicada")
        
    for detail in audit.details:
        if detail.counted_quantity is not None and detail.difference != 0:
            # Generate Adjustment
            movement_type = MovementType.IN if detail.difference > 0 else MovementType.OUT
            await WMSService.register_movement(
                db=db,
                product_id=detail.product_id,
                warehouse_id=audit.warehouse_id,
                movement_type=movement_type,
                movement_subtype=MovementSubtype.ADJUSTMENT,
                quantity=abs(detail.difference),
                reference=f"Ajuste Auditoría: {audit.name}",
                tenant_id=tenant_id,
                user_id=current_user.id,
                user_name=current_user.username
            )
            
    audit.status = "COMPLETED"
    await db.commit()
    return {"message": "Auditoría aplicada y ajustes de inventario generados"}
