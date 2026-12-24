"""ShelfLifeConfigService managing UC-038 rules, prep templates, layout, and catalog."""

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.ingredient import Ingredient
from app.models.label_template_config import LabelTemplateConfig
from app.models.prep_template import PrepTemplate
from app.models.shelf_life_item_type import ShelfLifeItemType
from app.models.shelf_life_label import ShelfLifeLabel
from app.models.shelf_life_rule import ShelfLifeRule
from app.models.stock import Stock
from app.schemas.shelf_life.label_template_config_request import (
    LabelTemplateConfigRequest,
)
from app.schemas.shelf_life.label_template_config_response import (
    LabelTemplateConfigResponse,
)
from app.schemas.shelf_life.prep_template_response import PrepTemplateResponse
from app.schemas.shelf_life.prep_template_upsert_request import (
    PrepTemplateUpsertRequest,
)
from app.schemas.shelf_life.shelf_life_catalog_response import ShelfLifeCatalogResponse
from app.schemas.shelf_life.shelf_life_label_response import ShelfLifeLabelResponse
from app.schemas.shelf_life.shelf_life_rule_response import ShelfLifeRuleResponse
from app.schemas.shelf_life.shelf_life_rule_upsert_request import (
    ShelfLifeRuleUpsertRequest,
)


class ShelfLifeConfigService:
    """IT_ADMIN configuration service for shelf-life rules, prep templates, and label layout."""

    def __init__(self, db: Session) -> None:
        """Initialize ShelfLifeConfigService with DB session."""
        self.db = db

    def _require_ingredient(self, ingredient_id: str) -> Ingredient:
        """Return active ingredient or raise 404."""
        ingredient = (
            self.db.query(Ingredient)
            .filter(Ingredient.id == ingredient_id, Ingredient.is_deleted.is_(False))
            .first()
        )
        if ingredient is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "INGREDIENT_NOT_FOUND",
                    "message": "Ingredient not found",
                },
            )
        return ingredient

    def upsert_rule(self, data: ShelfLifeRuleUpsertRequest) -> ShelfLifeRule:
        """Create or update a ShelfLifeRule and sync opened_shelf_life_hours."""
        ingredient = self._require_ingredient(data.ingredient_id)
        rule = (
            self.db.query(ShelfLifeRule)
            .filter(
                ShelfLifeRule.ingredient_id == data.ingredient_id,
                ShelfLifeRule.is_deleted.is_(False),
            )
            .first()
        )
        if rule is None:
            rule = ShelfLifeRule(
                ingredient_id=data.ingredient_id,
                item_type=data.item_type,
                shelf_life_hours=data.shelf_life_hours,
                storage_condition=data.storage_condition,
                is_active=data.is_active,
                is_deleted=False,
            )
            self.db.add(rule)
        else:
            rule.item_type = data.item_type
            rule.shelf_life_hours = data.shelf_life_hours
            rule.storage_condition = data.storage_condition
            rule.is_active = data.is_active
        ingredient.opened_shelf_life_hours = data.shelf_life_hours
        ingredient.storage_condition = data.storage_condition
        ingredient.is_active = data.is_active
        if "specification" in data.model_fields_set:
            ingredient.specification = (
                data.specification.strip()
                if data.specification and data.specification.strip()
                else None
            )
        if "usage_instructions" in data.model_fields_set:
            ingredient.usage_instructions = (
                data.usage_instructions.strip()
                if data.usage_instructions and data.usage_instructions.strip()
                else None
            )
        if "image_url" in data.model_fields_set:
            ingredient.image_url = (
                data.image_url.strip() if data.image_url and data.image_url.strip() else None
            )
        if data.primary_expiry_date is not None:
            stock_rows = (
                self.db.query(Stock)
                .filter(
                    Stock.ingredient_id == data.ingredient_id,
                    Stock.is_deleted.is_(False),
                )
                .all()
            )
            for stock in stock_rows:
                stock.primary_expiry_date = data.primary_expiry_date
        self.db.commit()
        self.db.refresh(rule)
        return rule

    def upsert_prep_template(self, data: PrepTemplateUpsertRequest) -> PrepTemplate:
        """Create or update a PrepTemplate."""
        if data.source_ingredient_id:
            self._require_ingredient(data.source_ingredient_id)
        template: PrepTemplate | None = None
        if data.template_id:
            template = (
                self.db.query(PrepTemplate)
                .filter(
                    PrepTemplate.id == data.template_id,
                    PrepTemplate.is_deleted.is_(False),
                )
                .first()
            )
        if template is None:
            template = PrepTemplate(
                code=data.code.strip() if data.code and data.code.strip() else None,
                name=data.name,
                source_ingredient_id=data.source_ingredient_id or None,
                unit=data.unit,
                prep_shelf_life_hours=data.prep_shelf_life_hours,
                storage_condition=data.storage_condition,
                is_active=data.is_active,
                is_deleted=False,
            )
            self.db.add(template)
        else:
            if "code" in data.model_fields_set:
                template.code = data.code.strip() if data.code and data.code.strip() else None
            template.name = data.name
            if data.source_ingredient_id is not None:
                template.source_ingredient_id = data.source_ingredient_id or None
            template.unit = data.unit
            template.prep_shelf_life_hours = data.prep_shelf_life_hours
            template.storage_condition = data.storage_condition
            template.is_active = data.is_active
        self.db.commit()
        self.db.refresh(template)
        return template

    def upsert_label_config(self, data: LabelTemplateConfigRequest) -> LabelTemplateConfig:
        """Create or update the global thermal Date label template configuration."""
        config = self.db.query(LabelTemplateConfig).first()
        if config is None:
            config = LabelTemplateConfig(
                header_title=data.header_title,
                show_type_badge=data.show_type_badge,
                show_started_at=data.show_started_at,
                show_created_by=data.show_created_by,
                storage_note=data.storage_note,
            )
            self.db.add(config)
        else:
            config.header_title = data.header_title
            config.show_type_badge = data.show_type_badge
            config.show_started_at = data.show_started_at
            config.show_created_by = data.show_created_by
            config.storage_note = data.storage_note
        self.db.commit()
        self.db.refresh(config)
        return config

    def get_catalog(
        self,
        *,
        branch_id: str | None = None,
        mode: ShelfLifeItemType | None = None,
    ) -> ShelfLifeCatalogResponse:
        """Return shelf-life rules, prep templates, label config, and tracked branch labels."""
        rules = (
            self.db.query(ShelfLifeRule)
            .filter(ShelfLifeRule.is_deleted.is_(False), ShelfLifeRule.is_active.is_(True))
            .all()
        )
        templates = (
            self.db.query(PrepTemplate)
            .filter(PrepTemplate.is_deleted.is_(False), PrepTemplate.is_active.is_(True))
            .all()
        )
        config = self.db.query(LabelTemplateConfig).first()
        label_query = self.db.query(ShelfLifeLabel).filter(ShelfLifeLabel.is_deleted.is_(False))
        if branch_id:
            label_query = label_query.filter(ShelfLifeLabel.branch_id == branch_id)
        if mode is not None:
            label_query = label_query.filter(ShelfLifeLabel.label_type == mode)
        labels = label_query.order_by(ShelfLifeLabel.prepared_at.desc()).all()
        ing_ids = {lbl.ingredient_id for lbl in labels}
        ing_by_id = (
            {
                row.id: row
                for row in self.db.query(Ingredient).filter(Ingredient.id.in_(ing_ids)).all()
            }
            if ing_ids
            else {}
        )
        tpl_by_id = {t.id: t for t in templates}
        serialized_labels: list[ShelfLifeLabelResponse] = []
        for lbl in labels:
            item_name: str | None = None
            if lbl.prep_template_id and lbl.prep_template_id in tpl_by_id:
                tpl = tpl_by_id[lbl.prep_template_id]
                item_name = f"{tpl.name} ({tpl.code})" if tpl.code else tpl.name
            elif lbl.ingredient_id in ing_by_id:
                ing = ing_by_id[lbl.ingredient_id]
                item_name = f"{ing.name} ({ing.sku})" if ing.sku else ing.name
            resp = ShelfLifeLabelResponse.model_validate(lbl)
            serialized_labels.append(resp.model_copy(update={"item_name": item_name}))
        return ShelfLifeCatalogResponse(
            rules=[ShelfLifeRuleResponse.model_validate(r) for r in rules],
            prep_templates=[PrepTemplateResponse.model_validate(t) for t in templates],
            label_config=(
                LabelTemplateConfigResponse.model_validate(config) if config is not None else None
            ),
            labels=serialized_labels,
        )
