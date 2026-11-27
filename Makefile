.PHONY: help up-mininet up down status check wait-onos test-mn test-onos mn-onos topo topo-no-tc h1 h2 h3 h4 test-topo test-block test-policy test-failover test-all ui capture-of mn-shell mn-clean onos-logs onos-cli

help:
	@echo "Các lệnh hay dùng:"
	@echo "  make up-mininet    - Build & chạy riêng container Mininet"
	@echo "  make up            - Build & chạy toàn bộ lab (ONOS + Mininet)"
	@echo "  make wait-onos     - Chờ ONOS khởi động xong và xác nhận các app đã ACTIVE"
	@echo "  make test-onos     - Kiểm tra nhanh Mininet (tree,2,2) nối ONOS + pingall"
	@echo "  make mn-onos       - Mở Mininet tương tác nối ONOS (topo tree,2,2 mẫu)"
	@echo "  make topo          - Chạy topology hình thoi 4S-4H (TCLink + dịch vụ h3/h4) nối ONOS"
	@echo "  make topo-no-tc    - Chạy topology hình thoi 4S-4H không dùng TCLink (dự phòng)"
	@echo "  make h1 / h2       - Mở terminal bên trong host h1..h4 (chạy ping/curl/iperf3 song song)"
	@echo "  make ui            - Mở Web UI điều khiển SDN tại http://127.0.0.1:5000 (mở cạnh ONOS GUI)"
	@echo "  make test-topo     - Kiểm chứng tự động Topology 4S-4H (8 links, pingall, TCLink, HTTP/iperf3)"
	@echo "  make test-block    - Kiểm chứng tự động Chặn & gỡ chặn luồng (L3 và L4)"
	@echo "  make test-policy   - Kiểm chứng tự động Policy Routing (đối xứng 2 chiều, ưu tiên & số liệu)"
	@echo "  make test-failover - Kiểm chứng tự động Failover & Failback khi đứt liên kết"
	@echo "  make test-all      - Chạy trọn bộ kịch bản kiểm chứng tự động (topo, block, policy, failover)"
	@echo "  make capture-of    - Bắt gói OpenFlow 1.3 ra docs/evidence/openflow_demo.pcap (mở bằng Wireshark)"
	@echo "  make down          - Dừng và dọn các container"
	@echo "  make status        - Xem trạng thái container"
	@echo "  make check         - Chạy kiểm tra môi trường (./scripts/check_env.sh)"
	@echo "  make test-mn       - Chạy 'mn --test pingall' độc lập trong container Mininet"
	@echo "  make mn-shell      - Mở bash trong container Mininet"
	@echo "  make mn-clean      - Chạy 'mn -c' trong container Mininet"
	@echo "  make onos-logs     - Xem log khởi động của ONOS"
	@echo "  make onos-cli      - Mở ONOS CLI qua SSH (mật khẩu mặc định: rocks)"

up-mininet:
	docker compose up -d --build mininet

up:
	docker compose up -d --build

wait-onos:
	./scripts/wait_onos.sh

test-onos:
	./scripts/test_onos_connection.sh

mn-onos:
	docker compose exec mininet mn --controller remote,ip=127.0.0.1,port=6653 --switch ovs,protocols=OpenFlow13 --topo tree,depth=2,fanout=2

topo:
	docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
	docker compose exec mininet python3 /workspace/topo/diamond_topo.py

topo-no-tc:
	docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
	docker compose exec mininet python3 /workspace/topo/diamond_topo.py --no-tc

h1 h2 h3 h4:
	@docker compose exec mininet bash -c '\
	  pid=$$(ps -eww -o pid=,args= | awk -v t="mininet:$$1" "\$$NF == t {print \$$1; exit}"); \
	  if [ -z "$$pid" ]; then \
	    echo "[LỖI] Chưa thấy host $$1 hoạt động. Hãy chạy \"make topo\" ở một terminal khác trước!" >&2; \
	    exit 1; \
	  fi; \
	  ip=$$(mnexec -a "$$pid" hostname -I | awk "{print \$$1}"); \
	  echo "=== Terminal trên $$1 ($$ip) | Gõ \"exit\" hoặc Ctrl+D để thoát ==="; \
	  exec mnexec -a "$$pid" env PS1="[$$1 $$ip]# " bash --norc -i' _ $@

test-topo:
	./scripts/wait_onos.sh 120
	docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
	docker compose exec -T mininet python3 /workspace/topo/diamond_topo.py --test
	docker compose exec -T mininet mn -c >/dev/null 2>&1 || true

test-block:
	./scripts/test_blocking.sh

test-policy:
	./scripts/test_policy.sh

test-failover:
	./scripts/test_failover.sh

test-all: test-topo test-block test-policy test-failover

ui:
	python3 app/web_ui.py

capture-of:
	./scripts/capture_openflow.sh

down:
	docker compose down

status:
	docker compose ps

check:
	./scripts/check_env.sh

# Dùng controller thử nghiệm ở cổng 6654 để không đụng ONOS đang giữ cổng 6653
test-mn:
	docker compose exec mininet mn --controller ovsc,port=6654 --test pingall

mn-shell:
	docker compose exec mininet bash

mn-clean:
	docker compose exec mininet mn -c

onos-logs:
	docker compose logs -f onos

onos-cli:
	ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p 8101 onos@127.0.0.1
