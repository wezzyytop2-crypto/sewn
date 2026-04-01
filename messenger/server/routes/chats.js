const express = require('express');
const { pool } = require('../db');
const { authMiddleware } = require('../auth');

const router = express.Router();
router.use(authMiddleware);

router.get('/', async (req, res) => {
  try {
    const result = await pool.query(`
      SELECT c.*,
        (SELECT json_agg(json_build_object('id', u.id, 'username', u.username, 'display_name', u.display_name, 'avatar', u.avatar))
         FROM chat_members cm2 JOIN users u ON u.id = cm2.user_id WHERE cm2.chat_id = c.id) as members,
        (SELECT json_build_object('id', m.id, 'content', m.content, 'type', m.type, 'sender_name', m.sender_name, 'created_at', m.created_at)
         FROM messages m WHERE m.chat_id = c.id ORDER BY m.created_at DESC LIMIT 1) as last_message,
        (SELECT COUNT(*)::int FROM messages m WHERE m.chat_id = c.id AND m.is_read = false AND m.sender_id != $1) as unread_count
      FROM chats c
      JOIN chat_members cm ON cm.chat_id = c.id AND cm.user_id = $1
      ORDER BY (SELECT MAX(created_at) FROM messages WHERE chat_id = c.id) DESC NULLS LAST, c.created_at DESC
    `, [req.user.id]);

    const chats = result.rows.map(chat => {
      if (chat.type === 'private' && chat.members) {
        const other = chat.members.find(m => m.id !== req.user.id);
        if (other) {
          chat.display_name = other.display_name;
          chat.display_avatar = other.avatar;
        }
      }
      return chat;
    });

    res.json({ chats });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: 'Server error' });
  }
});

router.post('/', async (req, res) => {
  try {
    const { user_id, type = 'private', name } = req.body;

    if (type === 'private' && user_id) {
      const existing = await pool.query(`
        SELECT c.id FROM chats c
        JOIN chat_members cm1 ON cm1.chat_id = c.id AND cm1.user_id = $1
        JOIN chat_members cm2 ON cm2.chat_id = c.id AND cm2.user_id = $2
        WHERE c.type = 'private'
      `, [req.user.id, user_id]);

      if (existing.rows.length) {
        return res.json({ chat_id: existing.rows[0].id });
      }
    }

    const chatResult = await pool.query(
      'INSERT INTO chats (type, name) VALUES ($1, $2) RETURNING id',
      [type, name || null]
    );
    const chatId = chatResult.rows[0].id;

    await pool.query('INSERT INTO chat_members (chat_id, user_id) VALUES ($1, $2)', [chatId, req.user.id]);
    if (user_id && user_id !== req.user.id) {
      await pool.query('INSERT INTO chat_members (chat_id, user_id) VALUES ($1, $2)', [chatId, user_id]);
    }

    res.json({ chat_id: chatId });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: 'Server error' });
  }
});

module.exports = router;
