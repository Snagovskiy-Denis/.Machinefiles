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

-- vim-navigation
rex.bind("ctrl+shift+l", "client.tab.next")
rex.bind("ctrl+shift+h", "client.tab.previous")
rex.bind("ctrl+shift+j", "session.next")
rex.bind("ctrl+shift+k", "session.previous")
-- ctrl+k = session picker

local pane_leader = "ctrl+shift+m"
rex.bind(pane_leader .. ">l", "pane.focus.right")
rex.bind(pane_leader .. ">h", "pane.focus.left")
rex.bind(pane_leader .. ">j", "pane.focus.down")
rex.bind(pane_leader .. ">k", "pane.focus.up")
-- end

