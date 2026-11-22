# Container Mininet + Open vSwitch (ghim trên Ubuntu 22.04 LTS để đồng bộ giữa các máy Ubuntu)
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    mininet \
    openvswitch-switch \
    openvswitch-testcontroller \
    iproute2 \
    iputils-ping \
    net-tools \
    iperf \
    iperf3 \
    tcpdump \
    traceroute \
    curl \
    jq \
    ethtool \
    psmisc \
    procps \
    python3 \
    python3-requests \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/* \
  && ([ -e /usr/bin/ovs-controller ] || ln -s /usr/bin/ovs-testcontroller /usr/bin/ovs-controller)

WORKDIR /workspace
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
