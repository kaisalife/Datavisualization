use winio::prelude::*;
use crate::api;
use crate::bridge::{BridgeMessage, BridgeServer};
use crate::messages::MainMessage;
use crate::state::{AppMode, AppSettings};
use crate::{Error, MainModel};

impl Component for MainModel {
    type Error = Error;
    type Event = ();
    type Init<'a> = ();
    type Message = MainMessage;

    async fn init(_init: Self::Init<'_>, sender: &ComponentSender<Self>) -> std::result::Result<Self, Error> {
        let init_t0 = std::time::Instant::now();
        let settings = AppSettings::load();
        let backend_display = settings.backend_display();
        tracing::debug!(ms = init_t0.elapsed().as_millis() as u64, "startup_settings_loaded");

        // 创建桥接通道
        let (tx, rx) = tokio::sync::mpsc::unbounded_channel::<BridgeMessage>();

        // 在 tokio 运行时中启动桥接 HTTP 服务器
        let port = crate::runtime::tokio_handle()
            .block_on(async { BridgeServer::start(tx).await })
            .expect("桥接服务器启动失败")
            .port;

        init! {
            // 700 高度可在 1366x768 屏幕上完整露出输入区；不要改回 800（会超出屏幕）
            window: Window = (()) => { text: "DataVisual - 多源数据可视化平台", size: Size::new(1200.0, 700.0) },
            webview: WebView = (&window),
        }
        // WinUI 默认按层叠位置摆放，可能把 700 高的窗口放到屏幕下半部；
        // 显式靠左上，保证 1366x768 目标机上输入区不需要手动拖窗口才能看见。
        window.set_loc(Point::new(20.0, 20.0))?;

        // 加载 HTML 并注入拆分的 CSS/JS，替换端口占位符
        let css = include_str!("app.css");
        let js = [
            include_str!("js/state.js"),
            include_str!("js/utils.js"),
            include_str!("js/messages.js"),
            include_str!("js/charts.js"),
            include_str!("js/assets.js"),
            include_str!("js/sidebar.js"),
            include_str!("js/settings.js"),
            include_str!("js/input.js"),
            include_str!("js/onboarding.js"),
            include_str!("js/api.js"),
            include_str!("js/trace.js"),
            include_str!("js/preview.js"),
            include_str!("js/export.js"),
            include_str!("js/skills.js"),
        ].concat();
        let html = include_str!("app.html")
            .replace("__CSS__", css)
            .replace("__JS__", &js)
            .replace("__BRIDGE_PORT__", &port.to_string());
        webview.set_html(&html)?;

        // 显示窗口
        window.set_visible(true)?;
        let _ = window.set_backdrop(Backdrop::Mica);
        tracing::info!(ms = init_t0.elapsed().as_millis() as u64, "frontend_window_visible");

        let client = api::ApiClient::new(&settings.backend_url, &settings.api_key);

        let mut model = Self {
            window,
            webview,
            app_mode: AppMode::Chat,
            files: Vec::new(),
            project_files: Vec::new(),
            is_generating: false,
            backend_url: backend_display,
            client,
            task_id: None,
            conversation_id: None,
            conversations: Vec::new(),
            selected_db: None,
            settings,
            show_settings: false,
            bridge_rx: Some(rx),
        };

        // 注入后端地址到 JS（供 Trace WebSocket 直连，避免硬编码）
        let backend_for_js = model.settings.backend_url.clone();
        model.js_set_backend(&backend_for_js);

        // HTML 加载后会自动通过桥接发送 loadHistory 请求
        let _ = sender;
        Ok(model)
    }

    async fn start(&mut self, sender: &ComponentSender<Self>) -> ! {
        // 在 tokio 运行时中转发桥接消息到主组件
        if let Some(rx) = self.bridge_rx.take() {
            let sender = sender.clone();
            crate::runtime::tokio_handle().spawn(async move {
                let mut rx = rx;
                while let Some(msg) = rx.recv().await {
                    sender.post(MainMessage::BridgeAction(msg));
                }
            });
        }

        start! {
            sender, default: MainMessage::Noop,
            self.window => { WindowEvent::Close => MainMessage::Close, WindowEvent::Resize => MainMessage::WindowResized },
            self.webview => { WebViewEvent::Navigated => MainMessage::Noop },
        }
    }

    async fn update_children(&mut self) -> std::result::Result<bool, Error> {
        let a: std::result::Result<bool, Error> = update_children!(self.window);
        let b: std::result::Result<bool, Error> = update_children!(self.webview);
        Ok(a? || b?)
    }

    async fn update(&mut self, message: Self::Message, sender: &ComponentSender<Self>) -> std::result::Result<bool, Error> {
        match message {
            MainMessage::Noop => Ok(false),
            MainMessage::Close => {
                sender.output(());
                Ok(false)
            }
            MainMessage::WindowResized => Ok(true),
            MainMessage::BridgeAction(msg) => self.handle_bridge_action(msg, sender).await,
            MainMessage::TaskStarted(task_id) => self.handle_task_started(task_id),
            MainMessage::ConversationAssigned(conversation_id) => {
                self.handle_conversation_assigned(conversation_id)
            }
            MainMessage::ConversationAssetsLoaded(assets) => {
                self.handle_conversation_assets_loaded(assets)
            }
            MainMessage::TaskCompleted { charts, html_files, codes, context_cards } => {
                self.handle_task_completed(charts, html_files, codes, context_cards)
            }
            MainMessage::TaskFailed(err) => self.handle_task_failed(err),
            MainMessage::TaskCancelled => self.handle_task_cancelled(),
            MainMessage::ChartReady(value) => self.handle_chart_ready(value),
            MainMessage::AppendLog(msg) => self.handle_append_log(msg),
            MainMessage::SetStatus(msg) => self.handle_set_status(msg),
            MainMessage::BackendStatus { ok, message } => self.handle_backend_status(ok, message),
            MainMessage::SetProgress { percent, text } => self.handle_set_progress(percent, text),
            MainMessage::ShowToast { message, toast_type } => self.handle_show_toast(message, toast_type),
            MainMessage::OpenChartsDir(dir) => self.handle_open_charts_dir_exec(dir),
            MainMessage::RevealChart(path) => self.handle_reveal_chart_exec(path),
            MainMessage::HistoryLoaded { conversations, total } => self.handle_history_loaded(conversations, total),
            MainMessage::ConversationDetailLoaded(detail) => self.handle_conversation_detail_loaded(detail),
            MainMessage::ConversationDeleted => self.handle_conversation_deleted(sender),
            MainMessage::CodeCompleted(code) => self.handle_code_completed(code),
            MainMessage::DataProfileLoaded(profile) => self.handle_data_profile_loaded(profile),
            MainMessage::DbTablesLoaded(result) => self.handle_db_tables_loaded(result),
            MainMessage::SkillsLoaded(result) => self.handle_skills_loaded(result),
            MainMessage::SkillLoaded(result) => self.handle_skill_loaded(result),
            MainMessage::SkillSaved(result) => self.handle_skill_saved(result),
            MainMessage::SkillDeleted(result) => self.handle_skill_deleted(result),
            MainMessage::SkillPolished(result) => self.handle_skill_polished(result),
            MainMessage::SkillPolishFailed(message) => self.handle_skill_polish_failed(message),
            MainMessage::SkillOperationFailed { action, message } => {
                self.handle_skill_operation_failed(action, message)
            }
            MainMessage::ClipboardImageSaved(path) => self.handle_clipboard_image_saved(path),
        }
    }

    fn render(&mut self, _sender: &ComponentSender<Self>) -> std::result::Result<(), Error> {
        let csize = self.window.client_size()?;
        self.webview.set_loc(Point::new(0.0, 0.0))?;
        self.webview.set_size(Size::new(csize.width, csize.height))?;
        Ok(())
    }

    fn render_children(&mut self) -> std::result::Result<(), Error> {
        self.window.render()?;
        self.webview.render()?;
        Ok(())
    }
}
