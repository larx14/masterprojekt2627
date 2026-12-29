
import json

from config.business_time import column
from config.db_connection import db
from services.agent_service import AgentService
from services.activity_service import ActivityService
from services.user_service import writer_for


class ChatService:

    @staticmethod
    def save_message(process_id, role, content):
        db.execute(
            """
            INSERT INTO public.chat_messages (
                process_id, role, content
            )
            VALUES (%s, %s, %s)
            """,
            (process_id, role, content)
        )

    @staticmethod
    def get_messages(process_id):
        return db.execute(
            """
            SELECT id, role, content, {created}
            FROM public.chat_messages
            WHERE process_id = %s
            ORDER BY created_at ASC
            """.format(created=column("chat_messages")),
            (process_id,)
        )

    @staticmethod
    def agent_message_counts():
        """{process_id: number of messages not written by the user} - one query for
        the red unread numbers of the process list (instead of loading every chat)."""
        rows = db.execute(
            """
            SELECT process_id, count(*)
            FROM public.chat_messages
            WHERE role <> 'user'
            GROUP BY process_id
            """
        )
        return {str(row[0]): int(row[1]) for row in rows or []}

    @staticmethod
    def run_agent(process_id, message, new_run=False,  trigger_context=None, user=None,):
        """
        Läuft im Hintergrund. Die User-Nachricht wurde schon gespeichert.
        new_run=True: neuer Lauf auch an einem Wartepunkt (E-Mail, Wiedervorlage),
        siehe AgentService.process_instruction.
        user: ID des ERPNext-Nutzers, der im Chat schreibt (services/user_service.py).
        """

        def notify(text):
            ChatService.save_message(process_id, "assistant", text)

        waiting = None

        try:
            kwargs = {
                "process_id": process_id,
                "notify": notify,
                "new_run": new_run,
            }

            if trigger_context is not None:

                kwargs["trigger_context"] = trigger_context

            if user:

                kwargs["writer"] = writer_for(user)

            result = AgentService.process_instruction(
                message,
                **kwargs,
            )
            notify(result["message"])
            # Buttons for the chat page while the agent waits (goods / invoice)
            waiting = result.get("waiting")

        except Exception as exc:
            notify(f"An error occurred while processing your request: {exc}")

        finally:
            # Erst NACH der letzten Nachricht beenden, damit das
            # Frontend beim letzten Abruf alles sieht.
            ActivityService.finish(process_id, waiting)

    @staticmethod
    def run_event(process_id, event, value, announcement):
        """
        Continues a waiting process with an event from another source than
        the chat (e.g. the invoice e-mail, Mail/invoice_service.py). Like
        run_agent: messages in the chat, status line, buttons afterwards.
        """

        def notify(text):
            ChatService.save_message(process_id, "assistant", text)

        notify(announcement)
        ActivityService.start(process_id)
        waiting = None

        try:
            result = AgentService.resume_with_event(process_id, event, value, notify=notify)
            notify(result["message"])
            waiting = result.get("waiting")

        except Exception as exc:
            notify(f"An error occurred while processing the {event} event: {exc}")

        finally:
            ActivityService.finish(process_id, waiting)
