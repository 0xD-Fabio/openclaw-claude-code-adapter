FROM ubuntu:22.04

RUN apt-get update -qq && apt-get install -y -qq \
    python3.11 python3.11-venv python3-pip curl lsof bash \
    && rm -rf /var/lib/apt/lists/* \
    && update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.11 1

# Create a non-root user so $HOME is a real user home
RUN useradd -m -s /bin/bash testuser

COPY --chown=testuser:testuser . /home/testuser/claude-code-adapter
WORKDIR /home/testuser/claude-code-adapter

# Make all stubs executable
RUN chmod +x test/stubs/*

USER testuser
ENV PATH="/home/testuser/claude-code-adapter/test/stubs:/usr/local/bin:/usr/bin:/bin"

CMD ["bash", "test/run_tests.sh"]
