TAG ?= dev
REGISTRY ?= ghcr.io/lpmi-13
VMS := desk app-server app-agent data ops
SHOP_REGISTRY := registry.northwind.internal
IMAGES := rootfs/generated/images
SYSTEM_IMAGES := rancher/mirrored-pause:3.10.2 rancher/mirrored-coredns-coredns:1.14.7

.PHONY: test service-tests generated shop-images shop-rootfs images e2e

test:
	uv run --group dev pytest -q
	python3 -m compileall -q services/quest services/payment playground tools kibana e2e
	python3 -m py_compile rootfs/common/usr/local/libexec/quest-shipper rootfs/ops/usr/local/libexec/quest-platform-init rootfs/ops/usr/local/libexec/quest-reconcile rootfs/ops/usr/local/libexec/quest-bot
	bash -n playground/publish.sh rootfs/desk/usr/local/libexec/quest-clone-platform

service-tests:
	docker build -q --target test services/orders >/dev/null
	docker build -q --target test services/storefront >/dev/null

generated:
	uv run python tools/generate_credentials.py
	uv run python tools/split_shop.py
	uv run python tools/generate_saved_objects.py

shop-images:
	docker build -q --target runtime -t $(SHOP_REGISTRY)/orders:1.0.0 services/orders
	docker build -q --target runtime --build-arg BAD_RELEASE=1 -t $(SHOP_REGISTRY)/orders:1.1.0-bad services/orders
	docker build -q --target runtime --build-arg BAD_RELEASE=2 -t $(SHOP_REGISTRY)/orders:1.1.1-slow services/orders
	docker build -q --target runtime -t $(SHOP_REGISTRY)/storefront:1.0.0 services/storefront
	docker build -q --target runtime --build-arg BAD_RELEASE=1 --build-arg BAD_PATH=/checkout -t $(SHOP_REGISTRY)/storefront:1.1.0-bad-checkout services/storefront
	docker build -q --target runtime --build-arg BAD_RELEASE=1 --build-arg BAD_PATH=/cart/checkout -t $(SHOP_REGISTRY)/storefront:1.1.0-bad-cart services/storefront
	docker build -q --target runtime --build-arg BAD_RELEASE=2 --build-arg BAD_PATH=/checkout -t $(SHOP_REGISTRY)/storefront:1.1.1-slow-checkout services/storefront
	docker build -q --target runtime --build-arg BAD_RELEASE=2 --build-arg BAD_PATH=/cart/checkout -t $(SHOP_REGISTRY)/storefront:1.1.1-slow-cart services/storefront
	docker build -q --target catalog -t $(SHOP_REGISTRY)/catalog:1.0.0 services/shop
	docker build -q --target catalog -t $(SHOP_REGISTRY)/catalog:1.1.0 services/shop
	docker build -q --target fulfilment -t $(SHOP_REGISTRY)/fulfilment:1.0.0 services/shop
	docker build -q --target fulfilment -t $(SHOP_REGISTRY)/fulfilment:1.1.0 services/shop
	@for image in $(SYSTEM_IMAGES); do docker pull -q $$image; done
	mkdir -p $(IMAGES)
	docker save -o $(IMAGES)/system.tar $(SYSTEM_IMAGES)
	docker save -o $(IMAGES)/shop.tar $(SHOP_REGISTRY)/orders:1.0.0 $(SHOP_REGISTRY)/orders:1.1.0-bad $(SHOP_REGISTRY)/orders:1.1.1-slow $(SHOP_REGISTRY)/storefront:1.0.0 $(SHOP_REGISTRY)/storefront:1.1.0-bad-checkout $(SHOP_REGISTRY)/storefront:1.1.0-bad-cart $(SHOP_REGISTRY)/storefront:1.1.1-slow-checkout $(SHOP_REGISTRY)/storefront:1.1.1-slow-cart $(SHOP_REGISTRY)/catalog:1.0.0 $(SHOP_REGISTRY)/catalog:1.1.0 $(SHOP_REGISTRY)/fulfilment:1.0.0 $(SHOP_REGISTRY)/fulfilment:1.1.0

# Both k3s nodes preload the shop archive. Rebuild both VM images after a shop-only edit.
shop-rootfs: shop-images
	docker build -f rootfs/Dockerfile --target app-server -t $(REGISTRY)/kibana-quest-app-server-rootfs:$(TAG) .
	docker build -f rootfs/Dockerfile --target app-agent -t $(REGISTRY)/kibana-quest-app-agent-rootfs:$(TAG) .

images: generated shop-images
	@for vm in $(VMS); do \
	  docker build -f rootfs/Dockerfile --target $$vm -t $(REGISTRY)/kibana-quest-$$vm-rootfs:$(TAG) . || exit 1; \
	done

e2e:
	uv run --group dev python e2e/run.py --tag $(TAG)
