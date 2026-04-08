"""
AI IT Support Chatbot - Flask Application
=========================================
Main entry point for the IT Support Chatbot web application.
"""

from flask import Flask, render_template, request, jsonify, session
from flask_cors import CORS
from datetime import datetime
import uuid
import os
import json
import logging
from logging.handlers import RotatingFileHandler

# Load environment variables from .env if present (dev only)
from dotenv import load_dotenv
load_dotenv()

# Import custom modules
from chatbot_engine import ITSupportChatbot
from database import DatabaseManager

# Initialize Flask application
app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')
CORS(app)  # Enable CORS for all routes

# Configuration
app.config['JSON_SORT_KEYS'] = False
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max request size

# ---- Render-compatible database path ----
# Render's filesystem is ephemeral except /tmp.
# Use DATABASE_PATH env var (set to /tmp/database/tickets.db in render.yaml)
db_path = os.environ.get('DATABASE_PATH', 'database/tickets.db')

# Initialize components
chatbot = ITSupportChatbot('rules.json')
db = DatabaseManager(db_path=db_path)

# ==================== LOGGING ====================

def setup_logging():
    """Configure application logging."""
    log_level = getattr(logging, os.environ.get('LOG_LEVEL', 'INFO').upper(), logging.INFO)

    formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

    # Always log to console (stdout) — Render captures this
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.setLevel(log_level)
    app.logger.addHandler(console_handler)
    app.logger.setLevel(log_level)

    # Optionally log to file if a writable logs dir exists
    log_file_env = os.environ.get('LOG_FILE', '')
    if log_file_env:
        try:
            log_dir = os.path.dirname(log_file_env)
            if log_dir:
                os.makedirs(log_dir, exist_ok=True)
            file_handler = RotatingFileHandler(
                log_file_env,
                maxBytes=10485760,  # 10MB
                backupCount=5
            )
            file_handler.setFormatter(formatter)
            file_handler.setLevel(log_level)
            app.logger.addHandler(file_handler)
        except Exception as e:
            app.logger.warning(f"Could not set up file logging: {e}")

setup_logging()

# ==================== HEALTH CHECK ====================

@app.route('/health')
def health():
    """Health check endpoint for Render."""
    return jsonify({'status': 'ok', 'timestamp': datetime.now().isoformat()})

# ==================== WEB ROUTES ====================

@app.route('/')
def index():
    if 'session_id' not in session:
        session['session_id'] = str(uuid.uuid4())
    return render_template('index.html')

@app.route('/admin')
def admin_dashboard():
    stats = db.get_ticket_statistics()
    return jsonify({
        'message': 'Admin Dashboard',
        'statistics': stats
    })

# ==================== API ROUTES - CHAT ====================

@app.route('/api/chat', methods=['POST'])
def chat():
    try:
        data = request.get_json()

        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        user_message = data.get('message', '').strip()
        session_id = data.get('session_id') or session.get('session_id') or str(uuid.uuid4())

        if not user_message:
            return jsonify({'success': False, 'error': 'Message is required'}), 400

        app.logger.info(f"Chat request - Session: {session_id}, Message: {user_message[:50]}")

        result = chatbot.get_response(user_message)

        db.log_chat_message(
            session_id=session_id,
            user_message=user_message,
            bot_response=result['response'],
            confidence=result.get('confidence'),
            category=result.get('category'),
            escalation_triggered=result.get('escalation_required', False)
        )

        response_data = {
            'success': True,
            'response': result['response'],
            'confidence': result.get('confidence', 0),
            'category': result.get('category', 'Unknown'),
            'escalation_required': result.get('escalation_required', False),
            'session_id': session_id,
            'timestamp': datetime.now().isoformat()
        }

        app.logger.info(f"Chat response - Category: {result.get('category')}, Confidence: {result.get('confidence')}")
        return jsonify(response_data)

    except Exception as e:
        app.logger.error(f"Error in chat endpoint: {str(e)}")
        return jsonify({'success': False, 'error': 'Internal server error', 'message': str(e)}), 500

@app.route('/api/chat/suggestions', methods=['GET'])
def get_suggestions():
    query = request.args.get('q', '').strip()
    if len(query) < 2:
        return jsonify({'suggestions': []})
    suggestions = chatbot.get_suggestions(query)
    return jsonify({'suggestions': suggestions, 'query': query})

@app.route('/api/chat/categories', methods=['GET'])
def get_categories():
    categories = chatbot.get_all_categories()
    return jsonify({'categories': categories, 'count': len(categories)})

# ==================== API ROUTES - TICKETS ====================

@app.route('/api/tickets', methods=['POST'])
def create_ticket():
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        required_fields = ['name', 'email', 'issue_description']
        for field in required_fields:
            if not data.get(field):
                return jsonify({'success': False, 'error': f'{field.replace("_", " ").title()} is required'}), 400

        result = db.create_ticket(
            name=data.get('name').strip(),
            email=data.get('email').strip().lower(),
            issue_description=data.get('issue_description').strip(),
            category=data.get('category', 'General'),
            priority=data.get('priority', 'Medium'),
            chat_session_id=data.get('session_id')
        )

        if result['success']:
            app.logger.info(f"Ticket created: {result['ticket_number']} for {data.get('email')}")

        return jsonify(result)

    except Exception as e:
        app.logger.error(f"Error creating ticket: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to create ticket', 'message': str(e)}), 500

@app.route('/api/tickets/<ticket_number>', methods=['GET'])
def get_ticket(ticket_number):
    ticket = db.get_ticket(ticket_number)
    if ticket:
        return jsonify({'success': True, 'ticket': ticket})
    return jsonify({'success': False, 'error': f'Ticket {ticket_number} not found'}), 404

@app.route('/api/tickets/user/<email>', methods=['GET'])
def get_user_tickets(email):
    limit = request.args.get('limit', 10, type=int)
    tickets = db.get_tickets_by_email(email, limit)
    return jsonify({'success': True, 'email': email, 'count': len(tickets), 'tickets': tickets})

@app.route('/api/tickets/<ticket_number>/status', methods=['PUT'])
def update_ticket_status(ticket_number):
    try:
        data = request.get_json()
        if not data or not data.get('status'):
            return jsonify({'success': False, 'error': 'Status is required'}), 400

        result = db.update_ticket_status(
            ticket_number=ticket_number,
            status=data.get('status'),
            resolution_notes=data.get('resolution_notes')
        )
        return jsonify(result)

    except Exception as e:
        app.logger.error(f"Error updating ticket: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to update ticket'}), 500

@app.route('/api/tickets', methods=['GET'])
def list_tickets():
    status = request.args.get('status')
    limit = request.args.get('limit', 50, type=int)
    offset = request.args.get('offset', 0, type=int)
    tickets = db.get_all_tickets(status=status, limit=limit, offset=offset)
    return jsonify({'success': True, 'count': len(tickets), 'tickets': tickets})

@app.route('/api/tickets/search', methods=['GET'])
def search_tickets():
    query = request.args.get('q', '').strip()
    limit = request.args.get('limit', 20, type=int)
    if not query:
        return jsonify({'success': False, 'error': 'Search query is required'}), 400
    tickets = db.search_tickets(query, limit)
    return jsonify({'success': True, 'query': query, 'count': len(tickets), 'tickets': tickets})

# ==================== API ROUTES - STATISTICS ====================

@app.route('/api/statistics', methods=['GET'])
def get_statistics():
    try:
        ticket_stats = db.get_ticket_statistics()
        return jsonify({
            'success': True,
            'statistics': {
                'tickets': ticket_stats,
                'timestamp': datetime.now().isoformat()
            }
        })
    except Exception as e:
        app.logger.error(f"Error getting statistics: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to get statistics'}), 500

# ==================== API ROUTES - CHAT SESSIONS ====================

@app.route('/api/sessions', methods=['POST'])
def start_session():
    try:
        data = request.get_json() or {}
        session_id = str(uuid.uuid4())

        db.start_chat_session(
            session_id=session_id,
            user_name=data.get('user_name'),
            user_email=data.get('user_email')
        )

        session['session_id'] = session_id
        return jsonify({'success': True, 'session_id': session_id, 'message': 'Session started successfully'})

    except Exception as e:
        app.logger.error(f"Error starting session: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to start session'}), 500

@app.route('/api/sessions/<session_id>/end', methods=['POST'])
def end_session(session_id):
    try:
        data = request.get_json() or {}
        result = db.end_chat_session(session_id=session_id, issue_resolved=data.get('issue_resolved', False))
        return jsonify({'success': result, 'message': 'Session ended' if result else 'Session not found'})
    except Exception as e:
        app.logger.error(f"Error ending session: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to end session'}), 500

@app.route('/api/sessions/<session_id>/history', methods=['GET'])
def get_session_history(session_id):
    try:
        history = db.get_chat_history(session_id)
        return jsonify({'success': True, 'session_id': session_id, 'count': len(history), 'history': history})
    except Exception as e:
        app.logger.error(f"Error getting session history: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to get session history'}), 500

# ==================== DIALOGFLOW INTEGRATION ====================

@app.route('/api/dialogflow/webhook', methods=['POST'])
def dialogflow_webhook():
    try:
        req = request.get_json()
        intent = req.get('queryResult', {}).get('intent', {}).get('displayName', '')
        query_text = req.get('queryResult', {}).get('queryText', '')

        app.logger.info(f"Dialogflow webhook - Intent: {intent}, Query: {query_text}")
        result = chatbot.get_response(query_text)

        response = {
            'fulfillmentText': result['response'],
            'fulfillmentMessages': [{'text': {'text': [result['response']]}}],
            'payload': {
                'confidence': result.get('confidence'),
                'category': result.get('category'),
                'escalation_required': result.get('escalation_required', False)
            }
        }
        return jsonify(response)

    except Exception as e:
        app.logger.error(f"Error in Dialogflow webhook: {str(e)}")
        return jsonify({'fulfillmentText': 'Sorry, I encountered an error processing your request.'})

# ==================== ERROR HANDLERS ====================

@app.errorhandler(404)
def not_found(error):
    return jsonify({'success': False, 'error': 'Endpoint not found'}), 404

@app.errorhandler(500)
def internal_error(error):
    app.logger.error(f"Internal server error: {str(error)}")
    return jsonify({'success': False, 'error': 'Internal server error'}), 500

@app.errorhandler(405)
def method_not_allowed(error):
    return jsonify({'success': False, 'error': 'Method not allowed'}), 405

# ==================== MAIN ====================

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    debug = os.environ.get('FLASK_ENV', 'production') != 'production'

    print("=" * 60)
    print("AI IT Support Chatbot Server")
    print("=" * 60)
    print(f"\nStarting server on port {port}...")
    print(f"Debug mode: {debug}")
    print(f"Access the chat interface at: http://localhost:{port}")
    print("\nPress Ctrl+C to stop the server\n")

    app.run(
        host='0.0.0.0',
        port=port,
        debug=debug,
        threaded=True
    )
