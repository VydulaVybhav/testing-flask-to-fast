from flask import Flask, render_template, request, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin

app = Flask(__name__)
app.config['SECRET_KEY'] = 'secret'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///site.db'
db = SQLAlchemy(app)
login_manager = LoginManager(app)


# --- Models ---

class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(20), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(60), nullable=False)

class Post(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False)
    content = db.Column(db.Text, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)

class Comment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    content = db.Column(db.Text, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False)

class Category(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)

class Tag(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)

class Dummy1(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.String(100))

class Dummy2(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.String(100))

class Dummy3(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.String(100))

class Dummy4(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.String(100))

class Dummy5(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.String(100))


# --- Auth ---

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


# --- Routes ---

@app.route('/')
def home():
    return render_template('index.html')

@app.route('/api/data1')
def api_data1():
    return jsonify({'key': 'value1', 'number': 1})

@app.route('/api/data2')
def api_data2():
    return jsonify({'key': 'value2', 'number': 2})

@app.route('/api/data3')
def api_data3():
    return jsonify({'key': 'value3', 'number': 3})

@app.route('/api/data4')
def api_data4():
    return jsonify({'key': 'value4', 'number': 4})

@app.route('/api/data5')
def api_data5():
    return jsonify({'key': 'value5', 'number': 5})

@app.route('/api/data6')
def api_data6():
    return jsonify({'key': 'value6', 'number': 6})

@app.route('/api/data7')
def api_data7():
    return jsonify({'key': 'value7', 'number': 7})

@app.route('/api/data8')
def api_data8():
    return jsonify({'key': 'value8', 'number': 8})

@app.route('/api/data9')
def api_data9():
    return jsonify({'key': 'value9', 'number': 9})

@app.route('/api/data10')
def api_data10():
    return jsonify({'key': 'value10', 'number': 10})


if __name__ == '__main__':
    db.create_all()
    app.run(debug=True)
