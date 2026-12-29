# Home Agent interactive shell environment
if [ -f /run/home-agent/shell.env ]; then
    . /run/home-agent/shell.env
fi
if [ -f /run/home-agent/secrets.env ]; then
    . /run/home-agent/secrets.env
fi

case ":${PATH}:" in
    *":/data/state/npm-global/bin:"*) ;;
    *) PATH="/data/state/npm-global/bin:${PATH}" ;;
esac
case ":${PATH}:" in
    *":/usr/local/bin:"*) ;;
    *) PATH="/usr/local/bin:${PATH}" ;;
esac
export PATH
export EDITOR="${EDITOR:-nano}"
export PS1='\[\033[1;36m\]home-agent\[\033[0m\]:\[\033[1;34m\]\w\[\033[0m\]\$ '

alias ll='ls -lah'
alias agyv='agy agentview'
alias agyl='agy login --no-browser'
