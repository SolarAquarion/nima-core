#!/bin/bash
# NIMA Claude Desktop Installer
# =============================
# Sets up MCP server for Claude Desktop app

set -e

NIMA_CORE_PATH="${NIMA_CORE_PATH:-$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)}"
MCP_SCRIPT="$NIMA_CORE_PATH/mcp/claude_desktop_mcp.py"
CONFIG_DIR="$HOME/Library/Application Support/Claude"
CONFIG_FILE="$CONFIG_DIR/claude_desktop_config.json"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

print_header() {
    echo -e "${BLUE}"
    echo "╔════════════════════════════════════════════════╗"
    echo "║   NIMA for Claude Desktop - MCP Installer     ║"
    echo "╚════════════════════════════════════════════════╝"
    echo -e "${NC}"
}

print_success() {
    echo -e "${GREEN}✓${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}⚠${NC} $1"
}

print_error() {
    echo -e "${RED}✗${NC} $1"
}

check_nima_api() {
    echo "Checking NIMA API..."
    if curl -s http://127.0.0.1:8766/health > /dev/null 2>&1; then
        print_success "NIMA API is running on http://127.0.0.1:8766"
        return 0
    else
        print_error "NIMA API is not reachable at http://127.0.0.1:8766"
        echo ""
        echo "Please start NIMA first:"
        echo "  cd ~/nima-core && python3 -m nima_core.api.server"
        return 1
    fi
}

check_python() {
    echo "Checking Python..."
    if command -v python3 &> /dev/null; then
        print_success "Python3 found: $(which python3)"
        return 0
    else
        print_error "Python3 not found. Please install Python 3.8+"
        return 1
    fi
}

verify_mcp_script() {
    echo "Verifying MCP script..."
    if [ -f "$MCP_SCRIPT" ]; then
        print_success "MCP script found: $MCP_SCRIPT"
        return 0
    else
        print_error "MCP script not found at: $MCP_SCRIPT"
        echo "Please set NIMA_CORE_PATH to the correct location:"
        echo "  export NIMA_CORE_PATH=/path/to/nima-core"
        return 1
    fi
}

install_config() {
    echo ""
    echo "Installing Claude Desktop config..."
    
    # Create config directory if needed
    mkdir -p "$CONFIG_DIR"
    
    # Get Python path
    PYTHON_PATH=$(which python3)
    
    # Get username for default user
    DEFAULT_USER=$(whoami)
    
    # Back up existing config before touching it
    [ -f "$CONFIG_FILE" ] && cp "$CONFIG_FILE" "$CONFIG_FILE.backup.$(date +%s)"

    # Merge nima-memory into mcpServers, preserving any other servers
    python3 << EOF
import json, os, sys

config_file = "$CONFIG_FILE"
server = {
    "command": "$PYTHON_PATH",
    "args": ["$MCP_SCRIPT"],
    "env": {
        "NIMA_API_URL": "http://127.0.0.1:8766",
        "NIMA_BOT_NAME": "$DEFAULT_USER",
    },
}

config = {}
if os.path.exists(config_file):
    try:
        with open(config_file, "r") as f:
            config = json.load(f)
    except Exception as e:
        print(f"Warning: could not parse existing config ({e}), starting fresh", file=sys.stderr)

config.setdefault("mcpServers", {})
config["mcpServers"]["nima-memory"] = server

with open(config_file, "w") as f:
    json.dump(config, f, indent=2)
    f.write("\n")
EOF

    print_success "Config written to: $CONFIG_FILE"
}

show_system_prompt() {
    echo ""
    echo -e "${BLUE}══════════════════════════════════════════════════${NC}"
    echo "SYSTEM PROMPT (Copy this into Claude Desktop)"
    echo -e "${BLUE}══════════════════════════════════════════════════${NC}"
    echo ""
    cat << 'EOF'
You have access to a memory system called NIMA (Neural Intelligence Memory Architecture). Use it to maintain continuity across conversations.

CRITICAL WORKFLOW:
1. BEFORE each response: Call nima_recall with a query based on the user's message
2. Use the recalled context to inform your response  
3. AFTER each response: Call nima_memorize to store key insights

EXAMPLES:
- User asks about auth: nima_recall {"query": "authentication system JWT"}
- After explaining: nima_memorize {"text": "User needs OAuth2 with refresh tokens", "memoryType": "semantic"}

MEMORY TYPES:
- episodic: Events/conversations (default)
- semantic: Facts and knowledge
- procedural: How-to steps and instructions
- insight: Discoveries and realizations
- decision: Choices and design decisions

ALWAYS call these tools. They are essential for context continuity.
EOF
    echo ""
    echo -e "${BLUE}══════════════════════════════════════════════════${NC}"
}

show_post_install() {
    echo ""
    echo "══════════════════════════════════════════════════"
    echo "NEXT STEPS"
    echo "══════════════════════════════════════════════════"
    echo ""
    echo "1. ${YELLOW}Copy the system prompt above${NC} into Claude Desktop:"
    echo "   Settings → Preferences → System Prompt"
    echo ""
    echo "2. ${YELLOW}Restart Claude Desktop${NC} to load the MCP server"
    echo "   (Cmd+Q then reopen)"
    echo ""
    echo "3. ${YELLOW}Test it${NC}: Start a conversation and say:"
    echo "   'Call nima_status to verify memory is working'"
    echo ""
    echo "══════════════════════════════════════════════════"
    echo "TROUBLESHOOTING"
    echo "══════════════════════════════════════════════════"
    echo ""
    echo "• Config location: $CONFIG_FILE"
    echo "• Check logs: ~/Library/Logs/Claude/"
    echo "• Test MCP manually: $MCP_SCRIPT"
    echo ""
    print_success "Installation complete!"
}

uninstall() {
    echo "Uninstalling NIMA MCP from Claude Desktop..."
    
    if [ -f "$CONFIG_FILE" ]; then
        # Backup first
        cp "$CONFIG_FILE" "$CONFIG_FILE.backup.$(date +%s)"
        
        # Remove nima-memory from config
        python3 << EOF
import json
import sys

try:
    with open('$CONFIG_FILE', 'r') as f:
        config = json.load(f)
    
    if 'mcpServers' in config and 'nima-memory' in config['mcpServers']:
        del config['mcpServers']['nima-memory']
        with open('$CONFIG_FILE', 'w') as f:
            json.dump(config, f, indent=2)
        print("Removed nima-memory from config")
    else:
        print("nima-memory not found in config")
except Exception as e:
    print(f"Error: {e}")
    sys.exit(1)
EOF
        
        print_success "Uninstalled. Config backed up."
        echo "Restart Claude Desktop to complete."
    else
        print_warning "No config file found at $CONFIG_FILE"
    fi
}

main() {
    print_header
    
    case "${1:-install}" in
        install)
            # Pre-flight checks
            check_python || exit 1
            verify_mcp_script || exit 1
            check_nima_api || exit 1
            
            # Install
            install_config
            
            # Show instructions
            show_system_prompt
            show_post_install
            ;;
        
        uninstall)
            uninstall
            ;;
        
        status)
            echo "Checking status..."
            if [ -f "$CONFIG_FILE" ]; then
                echo "Config file exists: $CONFIG_FILE"
                if grep -q "nima-memory" "$CONFIG_FILE" 2>/dev/null; then
                    print_success "nima-memory MCP is configured"
                else
                    print_warning "nima-memory not found in config"
                fi
            else
                print_warning "Config file not found"
            fi
            check_nima_api
            ;;
        
        *)
            echo "Usage: $0 [install|uninstall|status]"
            echo ""
            echo "Commands:"
            echo "  install   - Install NIMA MCP for Claude Desktop (default)"
            echo "  uninstall - Remove NIMA MCP from Claude Desktop"
            echo "  status    - Check installation status"
            exit 1
            ;;
    esac
}

main "$@"
