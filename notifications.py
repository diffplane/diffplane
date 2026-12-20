"""
Notification Integration for Diffplane

Sends notifications to Slack, Microsoft Teams, email, and other channels
when infrastructure changes occur or require attention.

Author: Diffplane
"""

import asyncio
import html
import os
import json
import logging
from typing import Dict, List, Optional, Any
from datetime import datetime
import httpx
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import smtplib

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = float(os.getenv("SMTP_TIMEOUT_SECONDS", "15"))



def safe_link(url: Any) -> str:
    """`url` if it is an http(s) link, else "#": no javascript: or data: links."""
    text = str(url or "").strip()
    return text if text.lower().startswith(("https://", "http://")) else "#"

class NotificationClient:
    """Base notification client"""
    
    def __init__(self, enabled: bool = True):
        self.enabled = enabled
    
    async def send(self, notification: Dict[str, Any]) -> bool:
        """Send notification"""
        if not self.enabled:
            logger.debug("Notifications disabled")
            return False
        return await self._send_impl(notification)
    
    async def _send_impl(self, notification: Dict[str, Any]) -> bool:
        """Implementation-specific send logic"""
        raise NotImplementedError


class SlackNotificationClient(NotificationClient):
    """Slack notification client using webhooks"""
    
    def __init__(
        self,
        webhook_url: str,
        channel: Optional[str] = None,
        username: str = "Diffplane",
        icon_emoji: str = ":rocket:",
        enabled: bool = True
    ):
        super().__init__(enabled)
        self.webhook_url = webhook_url
        self.channel = channel
        self.username = username
        self.icon_emoji = icon_emoji
        logger.info(f"Initialized Slack notifications (channel: {channel or 'default'})")
    
    async def _send_impl(self, notification: Dict[str, Any]) -> bool:
        """Send Slack notification"""
        try:
            # Build Slack message
            message = {
                "username": self.username,
                "icon_emoji": self.icon_emoji
            }
            
            if self.channel:
                message["channel"] = self.channel
            
            # Format notification based on type
            if notification.get("type") == "change_created":
                message["attachments"] = [self._format_change_created(notification)]
            elif notification.get("type") == "change_approved":
                message["attachments"] = [self._format_change_approved(notification)]
            elif notification.get("type") == "change_deployed":
                message["attachments"] = [self._format_change_deployed(notification)]
            elif notification.get("type") == "high_risk_alert":
                message["attachments"] = [self._format_high_risk_alert(notification)]
            else:
                message["text"] = notification.get("message", "Infrastructure change notification")
            
            # Send to Slack
            async with httpx.AsyncClient() as client:
                response = await client.post(self.webhook_url, json=message)
                
                if response.status_code == 200:
                    logger.info(f"Slack notification sent: {notification.get('type')}")
                    return True
                else:
                    logger.error(f"Slack notification failed: {response.status_code} - {response.text}")
                    return False
        
        except Exception as e:
            logger.error(f"Error sending Slack notification: {e}")
            return False
    
    def _format_change_created(self, notification: Dict[str, Any]) -> Dict:
        """Format change created notification"""
        change = notification.get("change", {})
        
        return {
            "color": self._risk_color(change.get("risk_level", "medium")),
            "title": f"New Change: {change.get('change_id')}",
            "title_link": change.get("url"),
            "text": change.get("title", "Infrastructure change detected"),
            "fields": [
                {
                    "title": "Environment",
                    "value": change.get("environment", "unknown"),
                    "short": True
                },
                {
                    "title": "Risk Level",
                    "value": change.get("risk_level", "unknown").upper(),
                    "short": True
                },
                {
                    "title": "Author",
                    "value": change.get("author", "unknown"),
                    "short": True
                },
                {
                    "title": "Resources Affected",
                    "value": str(change.get("resources_affected_count", 0)),
                    "short": True
                }
            ],
            "footer": "Diffplane",
            "ts": int(datetime.now().timestamp())
        }
    
    def _format_change_approved(self, notification: Dict[str, Any]) -> Dict:
        """Format change approved notification"""
        change = notification.get("change", {})
        approver = notification.get("approver", {})
        
        return {
            "color": "good",
            "title": f"Change Approved: {change.get('change_id')}",
            "title_link": change.get("url"),
            "fields": [
                {
                    "title": "Approved By",
                    "value": approver.get("username", "unknown"),
                    "short": True
                },
                {
                    "title": "Environment",
                    "value": change.get("environment", "unknown"),
                    "short": True
                }
            ],
            "footer": "Diffplane",
            "ts": int(datetime.now().timestamp())
        }
    
    def _format_change_deployed(self, notification: Dict[str, Any]) -> Dict:
        """Format change deployed notification"""
        change = notification.get("change", {})
        deployment = notification.get("deployment", {})
        
        success = deployment.get("status") == "success"
        
        return {
            "color": "good" if success else "danger",
            "title": f"Deployment {'Completed' if success else 'Failed'}: {change.get('change_id')}",
            "title_link": deployment.get("url"),
            "fields": [
                {
                    "title": "Environment",
                    "value": change.get("environment", "unknown"),
                    "short": True
                },
                {
                    "title": "Status",
                    "value": deployment.get("status", "unknown").upper(),
                    "short": True
                },
                {
                    "title": "Duration",
                    "value": f"{deployment.get('duration_seconds', 0)}s",
                    "short": True
                }
            ],
            "footer": "Diffplane",
            "ts": int(datetime.now().timestamp())
        }
    
    def _format_high_risk_alert(self, notification: Dict[str, Any]) -> Dict:
        """Format high risk alert"""
        change = notification.get("change", {})
        
        return {
            "color": "danger",
            "title": f"⚠️ High Risk Change Detected: {change.get('change_id')}",
            "title_link": change.get("url"),
            "text": notification.get("message", "High risk infrastructure change requires review"),
            "fields": [
                {
                    "title": "Risk Level",
                    "value": change.get("risk_level", "unknown").upper(),
                    "short": True
                },
                {
                    "title": "Environment",
                    "value": change.get("environment", "unknown"),
                    "short": True
                },
                {
                    "title": "Risk Factors",
                    "value": "\n".join(f"• {f}" for f in change.get("risk_factors", [])),
                    "short": False
                }
            ],
            "footer": "Diffplane",
            "ts": int(datetime.now().timestamp())
        }
    
    def _risk_color(self, risk_level: str) -> str:
        """Get Slack color for risk level"""
        colors = {
            "low": "good",
            "medium": "warning",
            "high": "danger",
            "critical": "danger"
        }
        return colors.get(risk_level.lower(), "warning")


class TeamsNotificationClient(NotificationClient):
    """Microsoft Teams notification client"""
    
    def __init__(
        self,
        webhook_url: str,
        enabled: bool = True
    ):
        super().__init__(enabled)
        self.webhook_url = webhook_url
        logger.info("Initialized Microsoft Teams notifications")
    
    async def _send_impl(self, notification: Dict[str, Any]) -> bool:
        """Send Teams notification"""
        try:
            # Build Teams message card
            card = self._build_message_card(notification)
            
            # Send to Teams
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    self.webhook_url,
                    json=card,
                    headers={"Content-Type": "application/json"}
                )
                
                if response.status_code == 200:
                    logger.info(f"Teams notification sent: {notification.get('type')}")
                    return True
                else:
                    logger.error(f"Teams notification failed: {response.status_code}")
                    return False
        
        except Exception as e:
            logger.error(f"Error sending Teams notification: {e}")
            return False
    
    def _build_message_card(self, notification: Dict[str, Any]) -> Dict:
        """Build Teams message card"""
        change = notification.get("change", {})
        
        return {
            "@type": "MessageCard",
            "@context": "https://schema.org/extensions",
            "summary": notification.get("message", "Infrastructure change notification"),
            "themeColor": self._get_theme_color(change.get("risk_level", "medium")),
            "title": f"{notification.get('type', '').replace('_', ' ').title()}",
            "sections": [
                {
                    "activityTitle": change.get("title", "Infrastructure Change"),
                    "activitySubtitle": f"Change ID: {change.get('change_id')}",
                    "facts": [
                        {"name": "Environment", "value": change.get("environment", "unknown")},
                        {"name": "Risk Level", "value": change.get("risk_level", "unknown").upper()},
                        {"name": "Author", "value": change.get("author", "unknown")}
                    ]
                }
            ],
            "potentialAction": [
                {
                    "@type": "OpenUri",
                    "name": "View Change",
                    "targets": [
                        {"os": "default", "uri": change.get("url", "#")}
                    ]
                }
            ]
        }
    
    def _get_theme_color(self, risk_level: str) -> str:
        """Get Teams theme color for risk level"""
        colors = {
            "low": "28a745",
            "medium": "ffc107",
            "high": "dc3545",
            "critical": "dc3545"
        }
        return colors.get(risk_level.lower(), "ffc107")


class EmailNotificationClient(NotificationClient):
    """Email notification client"""
    
    def __init__(
        self,
        smtp_host: str,
        smtp_port: int,
        smtp_user: str,
        smtp_password: str,
        from_address: str,
        to_addresses: List[str],
        use_tls: bool = True,
        enabled: bool = True
    ):
        super().__init__(enabled)
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.smtp_user = smtp_user
        self.smtp_password = smtp_password
        self.from_address = from_address
        self.to_addresses = to_addresses
        self.use_tls = use_tls
        logger.info(f"Initialized email notifications (to: {len(to_addresses)} recipients)")
    
    async def _send_impl(self, notification: Dict[str, Any]) -> bool:
        """Send email notification"""
        try:
            # Build email
            msg = MIMEMultipart("alternative")
            msg["Subject"] = self._build_subject(notification)
            msg["From"] = self.from_address
            msg["To"] = ", ".join(self.to_addresses)
            
            # Text and HTML versions
            text_body = self._build_text_body(notification)
            html_body = self._build_html_body(notification)
            
            msg.attach(MIMEText(text_body, "plain"))
            msg.attach(MIMEText(html_body, "html"))
            
            # smtplib blocks: off the event loop (which the deployment worker shares),
            # and bounded, so a black-holed mail server cannot hold a thread for good.
            def deliver() -> None:
                with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as server:
                    if self.use_tls:
                        server.starttls()
                    server.login(self.smtp_user, self.smtp_password)
                    server.send_message(msg)

            await asyncio.to_thread(deliver)
            
            logger.info(f"Email notification sent: {notification.get('type')}")
            return True
        
        except Exception as e:
            logger.error(f"Error sending email notification: {e}")
            return False
    
    def _build_subject(self, notification: Dict[str, Any]) -> str:
        """Build email subject"""
        change = notification.get("change", {})
        type_name = notification.get("type", "notification").replace("_", " ").title()
        
        return f"[Diffplane] {type_name} - {change.get('change_id', 'Unknown')}"
    
    def _build_text_body(self, notification: Dict[str, Any]) -> str:
        """Build plain text email body"""
        change = notification.get("change", {})
        
        body = f"""
{notification.get('type', 'notification').replace('_', ' ').title()}

Change ID: {change.get('change_id', 'Unknown')}
Environment: {change.get('environment', 'unknown')}
Risk Level: {change.get('risk_level', 'unknown').upper()}
Author: {change.get('author', 'unknown')}

{notification.get('message', '')}

View change: {change.get('url', 'N/A')}

---
Diffplane - Infrastructure Change Management
"""
        return body.strip()
    
    def _build_html_body(self, notification: Dict[str, Any]) -> str:
        """Build HTML email body"""
        change = notification.get("change", {})
        risk_color = self._get_risk_color(change.get("risk_level", "medium"))
        # Titles, authors and messages come from merge requests and commits: escaped,
        # so a title cannot add links or markup to an email Diffplane sends.
        e = lambda value: html.escape(str(value), quote=True)  # noqa: E731
        kind = e(str(notification.get('type', 'notification')).replace('_', ' ').title())
        title = e(change.get('title', 'Infrastructure Change'))
        change_id = e(change.get('change_id', 'Unknown'))
        environment = e(change.get('environment', 'unknown'))
        risk = e(str(change.get('risk_level', 'unknown')).upper())
        author = e(change.get('author', 'unknown'))
        message = e(notification.get('message', ''))
        url = e(safe_link(change.get('url')))

        return f"""
<!DOCTYPE html>
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; line-height: 1.6; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background: #2c3e50; color: white; padding: 20px; text-align: center; }}
        .content {{ background: #f8f9fa; padding: 20px; }}
        .badge {{ display: inline-block; padding: 4px 8px; border-radius: 4px; font-weight: bold; }}
        .risk-{risk_color} {{ background: {risk_color}; color: white; }}
        .button {{ display: inline-block; padding: 10px 20px; background: #007bff; color: white; text-decoration: none; border-radius: 4px; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h2>Diffplane</h2>
            <p>{kind}</p>
        </div>
        <div class="content">
            <h3>{title}</h3>
            <p><strong>Change ID:</strong> {change_id}</p>
            <p><strong>Environment:</strong> {environment}</p>
            <p><strong>Risk Level:</strong> <span class="badge risk-{risk_color}">{risk}</span></p>
            <p><strong>Author:</strong> {author}</p>
            <p>{message}</p>
            <p><a href="{url}" class="button">View Change</a></p>
        </div>
    </div>
</body>
</html>
"""
    
    def _get_risk_color(self, risk_level: str) -> str:
        """Get HTML color for risk level"""
        colors = {
            "low": "#28a745",
            "medium": "#ffc107",
            "high": "#dc3545",
            "critical": "#dc3545"
        }
        return colors.get(risk_level.lower(), "#ffc107")


class NotificationManager:
    """Manages multiple notification clients"""
    
    def __init__(self):
        self.clients: List[NotificationClient] = []
        logger.info("Initialized notification manager")
    
    def add_client(self, client: NotificationClient):
        """Add a notification client"""
        self.clients.append(client)
        logger.info(f"Added notification client: {client.__class__.__name__}")
    
    async def send_notification(
        self,
        notification_type: str,
        change: Dict[str, Any],
        message: str,
        **kwargs
    ) -> Dict[str, bool]:
        """
        Send notification to all configured clients
        
        Args:
            notification_type: Type of notification
            change: Change data
            message: Notification message
            **kwargs: Additional data for notification
            
        Returns:
            Dictionary of client names to success status
        """
        notification = {
            "type": notification_type,
            "change": change,
            "message": message,
            **kwargs
        }
        
        results = {}
        for client in self.clients:
            client_name = client.__class__.__name__
            try:
                success = await client.send(notification)
                results[client_name] = success
            except Exception as e:
                logger.error(f"Error sending notification via {client_name}: {e}")
                results[client_name] = False
        
        return results


def get_notification_manager() -> NotificationManager:
    """Factory function to create notification manager from config file or environment"""
    manager = NotificationManager()
    
    config_path = os.getenv("NOTIFICATIONS_CONFIG_PATH", "notifications_config.json")
    config = {}
    if os.path.exists(config_path):
        try:
            with open(config_path, 'r') as f:
                config = json.load(f)
        except Exception as e:
            logger.error(f"Failed to load notifications config from {config_path}: {e}")
            
    # Slack
    slack_webhook = config.get("slack_webhook_url") or os.getenv("SLACK_WEBHOOK_URL")
    if slack_webhook:
        slack_enabled = config.get("slack_enabled")
        if slack_enabled is None:
            slack_enabled = os.getenv("SLACK_ENABLED", "true").lower() == "true"
        manager.add_client(SlackNotificationClient(
            webhook_url=slack_webhook,
            channel=config.get("slack_channel") or os.getenv("SLACK_CHANNEL"),
            enabled=slack_enabled
        ))
    
    # Teams
    teams_webhook = config.get("teams_webhook_url") or os.getenv("TEAMS_WEBHOOK_URL")
    if teams_webhook:
        teams_enabled = config.get("teams_enabled")
        if teams_enabled is None:
            teams_enabled = os.getenv("TEAMS_ENABLED", "true").lower() == "true"
        manager.add_client(TeamsNotificationClient(
            webhook_url=teams_webhook,
            enabled=teams_enabled
        ))
    
    # Email
    smtp_host = config.get("smtp_host") or os.getenv("SMTP_HOST")
    if smtp_host:
        email_enabled = config.get("email_enabled")
        if email_enabled is None:
            email_enabled = os.getenv("EMAIL_ENABLED", "true").lower() == "true"
        
        smtp_port = config.get("smtp_port")
        if smtp_port is None:
            smtp_port_str = os.getenv("SMTP_PORT", "587")
            smtp_port = int(smtp_port_str) if smtp_port_str.isdigit() else 587
            
        smtp_user = config.get("smtp_user") if config.get("smtp_user") is not None else os.getenv("SMTP_USER", "")
        smtp_password = config.get("smtp_password") if config.get("smtp_password") is not None else os.getenv("SMTP_PASSWORD", "")
        from_address = config.get("email_from") or os.getenv("EMAIL_FROM", "diffplane@example.com")
        
        to_addresses_val = config.get("email_to")
        if to_addresses_val is not None:
            to_addresses = [t.strip() for t in to_addresses_val.split(",") if t.strip()]
        else:
            to_addresses = [t.strip() for t in os.getenv("EMAIL_TO", "").split(",") if t.strip()]
            
        use_tls = config.get("smtp_use_tls")
        if use_tls is None:
            use_tls = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
            
        manager.add_client(EmailNotificationClient(
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            smtp_user=smtp_user,
            smtp_password=smtp_password,
            from_address=from_address,
            to_addresses=to_addresses,
            use_tls=use_tls,
            enabled=email_enabled
        ))
    
    return manager
