require("plannotator.annotate").setup {}

rex.set("resume.trust.nvim", {
    command = { "nvim", "-S", rex.match.under("~/.local/state/nvim/sessions") },
})

rex.action {
    name = "open_url",
    title = "Open URL from Screen",
    category = "Terminal",
    run = function(ctx, args)
        local terminal = "com.superlogical.terminal"
        local res, err = rex.block.call(terminal, "format", {
            block_id = ctx.block_id,
            format = "text",
            trim = true,
            unwrap = true,
        })
        if not res or not res.content then
            error(err or "Failed to read terminal text", 0)
        end

        local urls = {}
        local seen = {}
        for url in res.content:gmatch("https?://%S+") do
            url = url:gsub("[.,;:!?'\"%)%]}>]+$", "")
            if not seen[url] then
                seen[url] = true
                table.insert(urls, 1, url)
            end
        end

        if #urls == 0 then
            error("No URLs found on screen", 0)
        end

        local target = urls[1]
        if #urls > 1 then
            target = rex.ui.pick {
                title = "Open URL",
                items = urls,
            }
            if not target then return end
        end

        local opener = os.getenv("WAYLAND_DISPLAY") or os.getenv("DISPLAY")
        if opener then
            local ok, exec_err = rex.exec.start({ "xdg-open", target }, { detach = true })
            if not ok then
                error(exec_err or "Failed to launch xdg-open", 0)
            end
        else
            rex.client.queue("client.url.open", { url = target })
        end
    end
}

-- my allacritty setup
rex.bind("ctrl+shift+u", "open_url")
rex.bind("ctrl+shift+space", "pane.copy_mode")
rex.bind("ctrl+shift+enter", "pane.split", { direction = "right" })
rex.bind("ctrl+shift+alt+enter", "pane.split", { direction = "down" })
-- end

rex.bind("ctrl+shift+r", "session.rename")
rex.bind("ctrl+k", "session.switch")
rex.bind("ctrl+shift+a", "client.activity")

-- vi-navigation
rex.bind("ctrl+shift+l", "client.tab.next")
rex.bind("ctrl+shift+h", "client.tab.previous")
rex.bind("ctrl+shift+j", "session.next")
rex.bind("ctrl+shift+k", "session.previous")

-- ctrl+w>hjkl moves between panes, the same as between nvim windows.
-- Not a "ctrl+w>h" sequence: rex would swallow ctrl+w in nvim too.
-- nvim gets ctrl+w forwarded and moves to a rex pane by itself (rex-navigator.nvim).
local function nvim_running(process)
    local fg = process and process.foreground
    if not fg then return false end
    if fg.name == "nvim" then return true end
    -- A script that opens nvim (oj, dmconf) is reported instead of nvim itself,
    -- but nvim is in the same process group, which is led by the script.
    local res = rex.exec({ "pgrep", "-g", tostring(fg.pid), "-x", "nvim" }, { timeout = 0.5 })
    return res ~= nil and res.ok
end

rex.action {
    name = "pane_prefix",
    title = "Pane Prefix (Ctrl+W)",
    category = "Navigation",
    run = function(ctx)
        local p = rex.block.call("com.superlogical.terminal", "process", {
            session_id = ctx.session_id,
            block_id = ctx.block_id,
        })
        if nvim_running(p) then
            local _, err = rex.call("block.event", {
                session_id = ctx.session_id,
                block_id = ctx.block_id,
                event = {
                    type = "key",
                    payload = {
                        key = "key_w",
                        mods = "ctrl",
                        consumed_mods = "",
                        text = "",
                        unshifted_codepoint = 119,
                        composing = false,
                        action = "press",
                    },
                },
            })
            if err then error(err, 0) end
            return
        end
        -- modes can be entered only with queue, and queue works only in an action
        rex.client.queue("client.mode.enter", { name = "panes", once = true })
    end,
}
rex.bind("ctrl+w", "pane_prefix")
rex.bind("panes/h", "pane.focus.left")
rex.bind("panes/j", "pane.focus.down")
rex.bind("panes/k", "pane.focus.up")
rex.bind("panes/l", "pane.focus.right")
rex.bind("panes/ctrl+w", "pane.send_key", { key = "ctrl+w" }) -- delete word in shell
rex.bind("panes/w", "pane.focus_next")

rex.bind("panes/-", "pane.resize", { direction = "top" }) -- doesn't work
rex.bind("panes/shift+=", "pane.resize", { direction = "down" })
rex.bind("panes/shift+.", "pane.resize", { direction = "right" })
rex.bind("panes/shift+,", "pane.resize", { direction = "left" })

rex.bind("panes/shift+h", "pane.move.left")
rex.bind("panes/shift+l", "pane.move.right")

rex.bind("ctrl+shift+z", "pane.zoom")
-- end
